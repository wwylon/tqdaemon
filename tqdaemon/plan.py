"""Read-only admission dry-run: which queued tasks the scheduler would start next.

Uses the shared ``evaluate_task`` decision engine (C-039) with a simulated occupancy
walk, then charges each accept against the host soft ``ResourceBudget`` (declared
resources only; a running task's measured use counts once). Learned estimates, live service probes and the P6 hold are not
simulated, so a task shown as ``start`` may still be held back.

Responses include ``approximate: true`` so callers (``tq why``, UI) do not treat a
``start`` verdict as a hard promise.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from tqdaemon import steer
from tqdaemon._db_tasks import get_queued_window
from tqdaemon.db import with_gpu_usage
from tqdaemon.filters import build_filter_context, evaluate_task, node_from_system
from tqdaemon.rows import row_get, row_resources
from tqdaemon.sched_score import format_breakdown, order_queued


def _measured_now(conn: sqlite3.Connection) -> dict[tuple[str, str], tuple[float, float]]:
    """(RAM, VRAM) in GiB of each task running on this computer, from its newest sample of the last two minutes."""
    rows = conn.execute(
        "SELECT r.project, r.task_id, h.ram_gib, h.vram_gib, MAX(h.ts) FROM runs r JOIN resource_history h "
        "ON h.run_id = r.run_id WHERE r.status = 'running' AND r.worker_id IS NULL AND h.ts >= ? GROUP BY r.run_id",
        (int(time.time()) - 120,),
    )
    return {(p, t): (float(ram or 0.0), float(vram or 0.0)) for p, t, ram, vram, _ts in rows}


def _locks(row: Any) -> set[str]:
    return {str(x) for x in (row_resources(row).get("locks") or [])}


def _gpu_budgets(conn: sqlite3.Connection, limits: dict[str, dict[str, float]]) -> dict[str, dict]:
    """Per-project daily GPU-hour budget: ``{project: {limit_hours, used_hours, remaining_hours}}``.

    Only projects with ``max_gpu_hours_day`` > 0 appear (same rule as the scheduler gate).
    """
    from tqdaemon.db import gpu_hours_today

    out: dict[str, dict] = {}
    for proj, lim in limits.items():
        cap = float(lim.get("max_gpu_hours_day", 0) or 0)
        if cap <= 0:
            continue
        used = float(gpu_hours_today(conn, proj))
        out[proj] = {
            "limit_hours": cap,
            "used_hours": round(used, 3),
            "remaining_hours": round(max(0.0, cap - used), 3),
        }
    return out


def _note_plan_admit(occ: dict[str, Any], row: Any, *, cpu: float, ram: float, gpu: float) -> None:
    """Mutate the occupancy snapshot as if ``row`` had just started (dry-run walk)."""
    proj = str(row["project"])
    occ["n_running"] = int(occ.get("n_running") or 0) + 1
    by = occ.setdefault("n_running_by_proj", {})
    by[proj] = int(by.get(proj, 0)) + 1
    occ.setdefault("cpu_by_proj", {})[proj] = float(occ["cpu_by_proj"].get(proj, 0.0)) + cpu
    occ.setdefault("ram_by_proj", {})[proj] = float(occ["ram_by_proj"].get(proj, 0.0)) + ram
    occ.setdefault("gpu_by_proj", {})[proj] = float(occ["gpu_by_proj"].get(proj, 0.0)) + gpu
    occ["total_cpu_declared"] = float(occ.get("total_cpu_declared") or 0.0) + cpu
    occ["total_ram_declared"] = float(occ.get("total_ram_declared") or 0.0) + ram
    locks = occ.setdefault("running_locks", set())
    locks |= _locks(row)
    pools = occ.setdefault("running_pools", {})
    for name, n in (row_resources(row).get("pools") or {}).items():
        pools[name] = int(pools.get(name, 0)) + int(n)
    op = str(row_get(row, "started_by", "") or "").strip()
    if op:
        ops = occ.setdefault("n_running_by_operator", {})
        ops[op] = int(ops.get(op, 0)) + 1
    if row_get(row, "exclusive", False):
        occ["has_exclusive"] = True
        if not occ.get("exclusive_task"):
            occ["exclusive_task"] = f"{proj}/{row['task_id']}"
    if row_get(row, "exclusive_project", False) and proj:
        xp = occ.setdefault("exclusive_projects", {})
        if proj not in xp:
            xp[proj] = f"{proj}/{row['task_id']}"


def build_plan(
    conn: sqlite3.Connection,
    cfg: dict[str, Any] | None = None,
    system: dict[str, Any] | None = None,
    *,
    limit: int = 20,
) -> dict[str, Any]:
    from tqdaemon.db import (
        blocked_projects,
        get_all_project_limits,
        get_config,
        get_queued_tasks,
        get_running_tasks,
    )
    from tqdaemon.resources import ResourceBudget, detect_system
    from tqdaemon.scheduler import (
        build_task_status_map,
        declared_resources,
        occupancy_from_running_rows,
    )

    cfg = get_config(conn) if cfg is None else cfg
    system_info = system if system is not None else detect_system()
    budget = ResourceBudget(system_info, cfg)
    status_map = build_task_status_map(conn)
    paused = set(blocked_projects(conn))
    running = get_running_tasks(conn)
    in_use = _measured_now(conn)
    for row in running:
        cpu, ram, gpu = declared_resources(row)
        # What a task uses already is in the live reading; only the rest of its declared share is still to come.
        used_ram, used_gpu = in_use.get((row["project"], row["task_id"]), (0.0, 0.0))
        budget.reserve(cpu, max(0.0, gpu - used_gpu), max(0.0, ram - used_ram))
    occ = occupancy_from_running_rows(running)
    headroom_now = budget.headroom()  # after running tasks, before any queued start
    steers = steer.load(conn)
    n = max(limit * 4, 256)
    if steers:
        candidates, more = get_queued_window(conn, limit=n, skip_projects=paused, steers=steers)
        status_map.update(more)
    else:
        candidates = get_queued_tasks(conn, limit=n, status_map=status_map, skip_projects=paused)
    queued, _usage, scores = order_queued(conn, candidates, occ, cfg, steers)
    raw_limits = get_all_project_limits(conn)
    start_limits = steer.apply_all_limits(raw_limits, steers)
    limits = {p: with_gpu_usage(conn, p, dict(lim)) for p, lim in start_limits.items()}
    gpu_budget = _gpu_budgets(conn, raw_limits)
    local = node_from_system(system_info)
    op_gpu = op_failed = op_wall = None
    if float(cfg.get("operator_max_gpu_hours_day") or 0) > 0:
        from tqdaemon.operator_quotas import operator_gpu_hours_today

        op_gpu = operator_gpu_hours_today(conn)
    if int(cfg.get("operator_max_failed_day") or 0) > 0:
        from tqdaemon.operator_quotas import operator_failed_runs_today

        op_failed = operator_failed_runs_today(conn)
    if float(cfg.get("operator_max_wall_hours_day") or 0) > 0:
        from tqdaemon.operator_quotas import operator_wall_hours_today

        op_wall = operator_wall_hours_today(conn)

    def _dep_status(proj: str, tid: str) -> str | None:
        return status_map.get((proj, tid))

    entries: list[dict[str, Any]] = []
    for row in queued[: max(1, int(limit))]:
        proj, tid = row["project"], row["task_id"]
        entry: dict[str, Any] = {"project": proj, "task_id": tid, "priority": row["priority"]}
        if (proj, tid) in scores:
            entry["score"] = scores[(proj, tid)]
            entry["score_text"] = format_breakdown(row["priority"], scores[(proj, tid)])
        if proj in steers:
            entry["steer"] = steers[proj].level
        cpu, ram, gpu = declared_resources(row)
        ctx = build_filter_context(
            occ,
            cfg,
            frozen=proj in paused,
            paused=proj in paused,
            project_limits=limits.get(proj) or {},
            dep_status=_dep_status,
            online_workers=1,
            skip_node_capacity=True,  # host soft fit stays on ResourceBudget (declared only)
            running_locks=set(occ.get("running_locks") or set()),
            operator_gpu_hours_today=op_gpu,
            operator_failed_today=op_failed,
            operator_wall_hours_today=op_wall,
        )
        fr = evaluate_task(row, local, ctx, cpu=cpu, ram=ram, gpu=gpu)
        if not fr.ok:
            entry.update(verdict="blocked", reason=fr.reason or "blocked")
            entries.append(entry)
            continue
        entry["need"] = {"cpu_cores": round(cpu, 2), "ram_gib": round(ram, 2), "gpu_vram_gib": round(gpu, 2)}
        entry["free"] = budget.headroom()  # after the starts ranked ahead of it
        ok, why = budget.fits(cpu, gpu, ram)
        if ok:
            budget.reserve(cpu, gpu, ram)
            _note_plan_admit(occ, row, cpu=cpu, ram=ram, gpu=gpu)
            entry.update(verdict="start", reason="")
        else:
            entry.update(verdict="blocked", reason=why)
        entries.append(entry)
    for n, e in enumerate((e for e in entries if e["verdict"] == "start"), 1):
        e["start_order"] = n
    out: dict[str, Any] = {
        "running": len(running),
        "paused_projects": sorted(paused),
        "would_start": sum(1 for e in entries if e["verdict"] == "start"),
        "approximate": True,
        "gpu_budget": gpu_budget,
        "headroom": headroom_now,
        "tasks": entries,
    }
    # Host measured CPU EMA when the caller passed live system_info (Why? / Plan UI).
    if system is not None:
        ema = system.get("cpu_used_cores_ema")
        if ema is None:
            ema = system.get("cpu_used_cores")
        if ema is not None:
            out["measured_cpu_cores"] = round(float(ema), 2)
    return out
