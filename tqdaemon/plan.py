"""Read-only admission dry-run: which queued tasks the scheduler would start next.

Approximation of one scheduler tick: queue order is the real one (priority, fairshare),
dependency and project-pause gates are applied, then each candidate is charged its
*declared* resources against the live budget. Learned estimates, services and
the P6 hold are not simulated, so a task shown as ``start`` may still be held back.

Responses include ``approximate: true`` so callers (``tq why``, UI) do not treat a
``start`` verdict as a hard promise.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from tqdaemon.filters import pool_limits, pool_size
from tqdaemon.rows import row_resources
from tqdaemon.sched_score import format_breakdown, order_queued


def _locks(row: sqlite3.Row) -> set[str]:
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
        unmet_dependency_label,
    )
    from tqdaemon.resources import ResourceBudget, detect_system
    from tqdaemon.scheduler import (
        build_task_status_map,
        declared_resources,
        occupancy_from_running_rows,
    )

    cfg = get_config(conn) if cfg is None else cfg
    budget = ResourceBudget(system if system is not None else detect_system(), cfg)
    status_map = build_task_status_map(conn)
    paused = set(blocked_projects(conn))
    running = get_running_tasks(conn)
    for row in running:
        cpu, ram, gpu = declared_resources(row)
        budget.reserve(cpu, gpu, ram)
    occ = occupancy_from_running_rows(running)
    headroom_now = budget.headroom()  # after running tasks, before any queued start
    queued, _usage, scores = order_queued(
        conn,
        get_queued_tasks(conn, limit=max(limit * 4, 256), status_map=status_map, skip_projects=paused),
        occ,
        cfg,
    )
    limits = get_all_project_limits(conn)
    caps = pool_limits(cfg.get("pools") or "")
    used_pools: dict[str, int] = {}
    for r in running:
        for name, n in (row_resources(r).get("pools") or {}).items():
            used_pools[name] = used_pools.get(name, 0) + int(n)
    held_locks: set[str] = set().union(*(_locks(r) for r in running)) if running else set()
    gpu_budget = _gpu_budgets(conn, limits)
    started_by_proj: dict[str, int] = {}
    entries: list[dict[str, Any]] = []
    for row in queued[: max(1, int(limit))]:
        proj, tid = row["project"], row["task_id"]
        entry: dict[str, Any] = {"project": proj, "task_id": tid, "priority": row["priority"]}
        if (proj, tid) in scores:
            entry["score"] = scores[(proj, tid)]
            entry["score_text"] = format_breakdown(row["priority"], scores[(proj, tid)])
        dep = unmet_dependency_label(conn, proj, tid, status_map=status_map, row=row)
        cap = int(float((limits.get(proj) or {}).get("max_tasks", 0) or 0))
        running_n = sum(1 for r in running if r["project"] == proj) + started_by_proj.get(proj, 0)
        if proj in paused:
            entry.update(verdict="blocked", reason="project paused or frozen")
        elif dep:
            entry.update(verdict="blocked", reason=f"waiting on {dep}")
        elif cap > 0 and running_n >= cap:
            entry.update(verdict="blocked", reason=f"project limit: {running_n}/{cap} running")
        elif _locks(row) & held_locks:
            entry.update(verdict="blocked", reason=f"lock(s) held: {', '.join(sorted(_locks(row) & held_locks))}")
        elif full := [
            n
            for n, w in (row_resources(row).get("pools") or {}).items()
            if used_pools.get(n, 0) + w > (pool_size(n, caps) or 0)
        ]:
            entry.update(verdict="blocked", reason=f"pool(s) full: {', '.join(full)}")
        elif row["requires_approval"] and not row["approved"]:
            entry.update(verdict="blocked", reason="waiting for approval")
        else:
            cpu, ram, gpu = declared_resources(row)
            b = gpu_budget.get(proj)
            if gpu > 0 and b and b["remaining_hours"] <= 0:
                entry.update(
                    verdict="blocked",
                    reason=f"project max_gpu_hours_day={b['limit_hours']:g} reached "
                    f"({b['used_hours']:.2f} h used today, UTC)",
                )
                entries.append(entry)
                continue
            entry["need"] = {"cpu_cores": round(cpu, 2), "ram_gib": round(ram, 2), "gpu_vram_gib": round(gpu, 2)}
            entry["free"] = budget.headroom()  # after the starts ranked ahead of it
            ok, why = budget.fits(cpu, gpu, ram)
            if ok:
                budget.reserve(cpu, gpu, ram)
                held_locks |= _locks(row)
                for name, n in (row_resources(row).get("pools") or {}).items():
                    used_pools[name] = used_pools.get(name, 0) + int(n)
                started_by_proj[proj] = started_by_proj.get(proj, 0) + 1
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
