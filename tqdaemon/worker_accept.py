"""Explain why a remote worker can or cannot accept a given task (C-047).

Reuses the same hard gates the claim path applies (drain / project allow-list /
dispatch / requires / capacity) without mutating the queue.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from tqdaemon._db_runs import worker_health
from tqdaemon.db import get_config
from tqdaemon.estimate import estimate_task_resources
from tqdaemon.filters import (
    FilterContext,
    filter_dispatch,
    filter_draining,
    filter_node_capacity,
    filter_project_allowed,
    filter_requires,
    filter_trust,
    node_from_worker,
    parse_worker_load,
)
from tqdaemon.rows import row_get, row_resources
from tqdaemon.scheduler import worker_slot_reserved


def diagnose_worker_accept(
    conn: sqlite3.Connection,
    worker_id: str,
    project: str,
    task_id: str,
) -> dict[str, Any]:
    """Return ``{ok, worker_id, project, task_id, health, can_accept, blockers[]}``.

    ``blockers`` entries are ``{gate, reason, code}`` in evaluation order.
    """
    out: dict[str, Any] = {
        "ok": True,
        "worker_id": worker_id,
        "project": project,
        "task_id": task_id,
        "health": None,
        "can_accept": False,
        "blockers": [],
    }
    wrow = conn.execute("SELECT * FROM workers WHERE worker_id = ?", (worker_id,)).fetchone()
    if wrow is None:
        out["ok"] = False
        out["blockers"].append({"gate": "lookup", "reason": f"worker {worker_id!r} not registered", "code": ""})
        return out

    cfg = get_config(conn)
    heartbeat_sec = float(cfg.get("heartbeat_sec", 30))
    health = worker_health(row_get(wrow, "last_seen"), heartbeat_sec=heartbeat_sec)
    out["health"] = health
    if health != "online" or str(row_get(wrow, "status") or "") not in ("online", "draining"):
        out["blockers"].append(
            {
                "gate": "health",
                "reason": f"worker health={health} status={row_get(wrow, 'status')}",
                "code": "tq.infra.worker_offline",
            }
        )

    trow = conn.execute(
        "SELECT * FROM tasks WHERE project = ? AND task_id = ?",
        (project, task_id),
    ).fetchone()
    if trow is None:
        out["ok"] = False
        out["blockers"].append({"gate": "lookup", "reason": f"task {project}/{task_id} not found", "code": ""})
        return out

    res_cpu, res_ram, res_vram = worker_slot_reserved(conn, worker_id)
    load = parse_worker_load(row_get(wrow, "load_json"))
    node = node_from_worker(wrow, reserved_cpu=res_cpu, reserved_ram=res_ram, reserved_vram=res_vram, load=load)
    ctx = FilterContext(online_workers=1)
    res = row_resources(trow)
    est = estimate_task_resources(conn, project, task_id, res)
    cpu = float(res.get("cpu_cores", 1) or 1)
    ram = float(est["ram_gib"])
    gpu = float(est["vram_gib"])

    checks = (
        ("draining", lambda: filter_draining(node)),
        ("project_allowed", lambda: filter_project_allowed(trow, node)),
        ("dispatch", lambda: filter_dispatch(trow, node, ctx)),
        ("requires", lambda: filter_requires(trow, node)),
        ("trust", lambda: filter_trust(trow, node)),
        ("capacity", lambda: filter_node_capacity(node, ctx, cpu=cpu, ram=ram, gpu=gpu)),
    )
    for gate, fn in checks:
        step = fn()
        if not step.ok:
            out["blockers"].append({"gate": gate, "reason": step.reason or gate, "code": step.code or ""})

    out["can_accept"] = len(out["blockers"]) == 0
    out["resources"] = {"cpu_cores": cpu, "ram_gib": ram, "gpu_vram_gib": gpu}
    return out
