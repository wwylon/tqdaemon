"""Aggregate queue reports for CLI / HTTP / MCP."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from tqdaemon import errors as tqerr
from tqdaemon.dt_utils import iso_utc
from tqdaemon.jsonutil import parse_json_obj


def _cause(status: str, code: str | None) -> str | None:
    """Why a run's time may be lost; None for stops that someone asked for."""
    if code == tqerr.STOP_RAM:
        return "ram_stop"
    if code in (tqerr.RUN_CAP, tqerr.RUN_CAP_NO_PROGRESS):
        return "cap"
    if str(code or "").startswith("tq.infra."):
        return "daemon_or_computer"
    return "failed" if status == "failed" else None


def lost_time(conn: sqlite3.Connection, *, since: str, project: str | None = None) -> list[dict[str, Any]]:
    """Hours per project spent in runs that ended in a RAM stop, a cap, a failure or a crash, worst first.

    ``lost_hours`` counts only the time after the last reported checkpoint; a run that never reported one (tq cannot
    know whether it saves) counts in full.
    """
    rows = conn.execute(
        "SELECT project, status, last_error_code, wall_sec, finished_at, metrics_json FROM runs "
        "WHERE started_at >= ? AND status NOT IN ('running', 'completed') AND wall_sec > 0 "
        "AND (? IS NULL OR project = ?)",
        (since, project, project),
    )
    acc: dict[str, dict[str, Any]] = {}
    for r in rows:
        cause = _cause(str(r["status"]), r["last_error_code"])
        if cause is None:
            continue
        wall = float(r["wall_sec"])
        lost = wall
        saved_at = parse_json_obj(r["metrics_json"]).get("_checkpoint_at")
        if saved_at and r["finished_at"]:
            try:
                end = datetime.fromisoformat(str(r["finished_at"]).replace("Z", "+00:00")).timestamp()
                lost = min(wall, max(0.0, end - float(saved_at)))
            except (TypeError, ValueError):
                pass
        p = acc.setdefault(str(r["project"]), {"runs": 0, "hours": 0.0, "lost_hours": 0.0, "by_cause": {}})
        p["runs"] += 1
        p["hours"] += wall / 3600
        p["lost_hours"] += lost / 3600
        p["by_cause"][cause] = p["by_cause"].get(cause, 0.0) + lost / 3600
    out = [
        {
            "project": name,
            "runs": p["runs"],
            "hours": round(p["hours"], 1),
            "lost_hours": round(p["lost_hours"], 1),
            "by_cause": {k: round(v, 1) for k, v in sorted(p["by_cause"].items(), key=lambda kv: -kv[1])},
        }
        for name, p in acc.items()
    ]
    return sorted(out, key=lambda p: p["lost_hours"], reverse=True)


def build_report(
    conn: sqlite3.Connection,
    *,
    project: str | None = None,
    days: int = 7,
) -> dict[str, Any]:
    days = max(1, min(int(days), 365))
    since = iso_utc(datetime.now(UTC) - timedelta(days=days))  # same format as stored started_at

    params: list[Any] = [since]
    proj_sql = ""
    if project:
        proj_sql = " AND project = ?"
        params.append(project)

    status_rows = conn.execute(
        f"SELECT status, COUNT(*) AS n FROM runs WHERE started_at >= ?{proj_sql} GROUP BY status",  # noqa: S608
        params,
    ).fetchall()
    by_status = {r["status"] or "unknown": int(r["n"]) for r in status_rows}

    err_params: list[Any] = []
    err_sql = "SELECT last_error_code, COUNT(*) AS n FROM tasks WHERE last_error_code IS NOT NULL"
    if project:
        err_sql += " AND project = ?"
        err_params.append(project)
    err_sql += " GROUP BY last_error_code ORDER BY n DESC LIMIT 20"
    by_error = {r["last_error_code"]: int(r["n"]) for r in conn.execute(err_sql, err_params).fetchall()}

    dur_row = conn.execute(
        f"SELECT AVG("  # noqa: S608
        f"  CASE WHEN finished_at IS NOT NULL AND started_at IS NOT NULL "
        f"  THEN (julianday(replace(finished_at,'Z','')) - julianday(replace(started_at,'Z',''))) * 86400.0 "
        f"  END"
        f") AS avg_sec, COUNT(*) AS n FROM runs "
        f"WHERE started_at >= ? AND status = 'completed'{proj_sql}",
        params,
    ).fetchone()
    avg_completed_sec = None
    if dur_row and dur_row["avg_sec"] is not None:
        avg_completed_sec = round(float(dur_row["avg_sec"]), 1)

    recent_fail = conn.execute(
        f"SELECT project, task_id, status, exit_code, started_at, finished_at "  # noqa: S608
        f"FROM runs WHERE started_at >= ? AND status IN ('failed','interrupted'){proj_sql} "
        f"ORDER BY run_id DESC LIMIT 25",
        params,
    ).fetchall()

    task_counts = conn.execute(
        "SELECT status, COUNT(*) AS n FROM tasks WHERE 1=1"  # noqa: S608
        + (" AND project = ?" if project else "")
        + " GROUP BY status",
        ([project] if project else []),
    ).fetchall()

    return {
        "since": since,
        "days": days,
        "project": project,
        "runs_by_status": by_status,
        "tasks_by_status": {r["status"]: int(r["n"]) for r in task_counts},
        "error_codes": by_error,
        "avg_completed_sec": avg_completed_sec,
        "recent_failures": [dict(r) for r in recent_fail],
        "lost_time": lost_time(conn, since=since, project=project),
    }
