"""Data of the Steering page and of ``tq steer``: each project's work, share, level and when its queue is done."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterable, Mapping
from typing import Any

from tqdaemon.db import get_config, is_project_frozen
from tqdaemon.project_limits import get_all_project_limits, get_all_set_limits
from tqdaemon.set_caps import SetCapChecker
from tqdaemon.steer import Steer, change, load_all
from tqdaemon.timeline_forecast import cached_forecast, forecast_timeline
from tqdaemon.usage_report import build_usage_report

HOURS = 168


def queue_done(forecast: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """``{project: {at, late, stuck}}``: when its last queued task ends. ``late``: some start after the window;
    ``stuck``: tasks that wait for something other than a free slot."""
    out: dict[str, dict[str, Any]] = {}

    def row(project: str) -> dict[str, Any]:
        return out.setdefault(project, {"at": None, "late": 0, "stuck": 0})

    for b in forecast.get("bars") or []:
        if b["kind"] == "queued":
            r = row(b["project"])
            r["at"] = max(r["at"] or "", b["end_at"])
            r["late"] += bool(b["clipped"])
    for t in forecast.get("not_shown") or []:
        r = row(t["project"])
        r["late" if t["reason"] == "beyond_window" else "stuck"] += 1
    return out


def level_of(s: Steer | None, frozen: bool, now: float) -> str:
    if frozen:
        return "hold"
    return s.level if s is not None and s.level != "hold" and s.active(now) else "normal"


def levels_now(conn: sqlite3.Connection) -> dict[str, str]:
    """Projects with a level other than normal; a hold only when it was set by steering (for the header mark)."""
    now = time.time()
    return {p: s.level for p, s in load_all(conn).items() if s.active(now)}


def build_steering(conn: sqlite3.Connection, set_paths: Mapping[str, str | None]) -> dict[str, Any]:
    """Every registered project, and every one with unfinished tasks."""
    now = time.time()
    steers = load_all(conn)
    limits = get_all_project_limits(conn)
    checker = SetCapChecker(get_all_set_limits(conn), dict(set_paths))
    counts: dict[str, dict[str, int]] = {}
    for r in conn.execute(
        "SELECT project, status, COUNT(*) AS n FROM tasks WHERE status = 'running' "
        "OR (status IN ('queued', 'stopped') AND enabled = 1) GROUP BY project, status"
    ):
        c = counts.setdefault(r["project"], {"running": 0, "waiting": 0})
        c["running" if r["status"] == "running" else "waiting"] += r["n"]
    usage = build_usage_report(conn, now - 86400, now)
    used = {r["project"]: r for r in usage["summary"]}
    cpu_total = sum(r["cpu_hours"] or 0 for r in used.values()) or 1.0
    done = queue_done(cached_forecast(conn, hours=HOURS))
    rows = []
    for p in sorted({*set_paths, *counts, *steers}):
        s = steers.get(p)
        level = level_of(s, is_project_frozen(conn, p), now)
        active = s if s is not None and s.active(now) and s.level == level else None
        caps = [
            {"set": path, "max_tasks": int(checker.caps[path].get("max_tasks", 0) or 0)}
            for path in checker.capped_ancestors(p)
            if checker.caps[path].get("max_tasks")
        ]
        rows.append(
            {
                "project": p,
                "set": set_paths.get(p),
                **counts.get(p, {"running": 0, "waiting": 0}),
                "cpu_pct": round(100 * (used.get(p, {}).get("cpu_hours") or 0) / cpu_total, 1),
                "gpu_hours": used.get(p, {}).get("gpu_run_hours") or 0,
                "level": level,
                "max_tasks": active.max_tasks if active else 0,
                "until_ts": active.until_ts if active else None,
                "until_empty": bool(active and active.until_empty),
                "set_by": active.set_by if active else "",
                "set_at": active.set_at if active else None,
                "own_limit": int(limits.get(p, {}).get("max_tasks", 0) or 0),
                "set_limit": min(caps, key=lambda c: c["max_tasks"]) if caps else None,
                "done": done.get(p),
            }
        )
    return {
        "projects": rows,
        "max_running": int(get_config(conn).get("max_running_tasks") or 0),
        "running": sum(c["running"] for c in counts.values()),
        "waiting": sum(c["waiting"] for c in counts.values()),
        "hours": HOURS,
    }


def preview(conn: sqlite3.Connection, changes: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """When each queue would be done with ``changes`` applied. Writes nothing."""
    steers = load_all(conn)
    frozen: dict[str, bool] = {}
    for c in changes:
        p, level = str(c["project"]), str(c["level"])
        frozen[p] = level == "hold"
        steers[p] = change(
            steers.get(p), level, max_tasks=int(c.get("max_tasks") or 0), until_ts=c.get("until_ts"), set_at=time.time()
        )
    data = forecast_timeline(conn, hours=HOURS, steers=steers, frozen_as=frozen)
    queued = [b for b in data["bars"] if b["kind"] == "queued"]
    return {"done": queue_done(data), "first_start_at": min((b["start_at"] for b in queued), default=None)}
