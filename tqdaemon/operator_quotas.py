"""Per-operator / agent quotas (C-036).

Global caps (``tq config set``) apply when a task has ``started_by`` set
(``TQ_OPERATOR`` / claim). Zero means off.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any


def _today_utc_day_start_unix() -> int:
    """Unix second at 00:00 UTC today (matches ``usage_snapshot.ts`` hour buckets)."""
    now = datetime.now(UTC)
    start = datetime(now.year, now.month, now.day, tzinfo=UTC)
    return int(start.timestamp())


def _today_utc_prefix() -> str:
    """ISO date prefix for ``runs.finished_at`` string compares."""
    return datetime.now(UTC).strftime("%Y-%m-%d")


def running_by_operator(running_rows: list[Any]) -> dict[str, int]:
    """Count currently-running tasks keyed by non-empty ``started_by``."""
    out: dict[str, int] = {}
    for r in running_rows:
        try:
            op = (r["started_by"] if hasattr(r, "keys") else None) or ""
        except (KeyError, IndexError, TypeError):
            op = ""
        op = str(op).strip()
        if not op:
            continue
        out[op] = out.get(op, 0) + 1
    return out


def operator_gpu_hours_today(conn: sqlite3.Connection) -> dict[str, float]:
    """Sum ``usage_snapshot.gpu_seconds`` for today (UTC) per operator."""
    start = _today_utc_day_start_unix()
    rows = conn.execute(
        "SELECT operator, SUM(gpu_seconds) AS g FROM usage_snapshot "
        "WHERE operator IS NOT NULL AND operator != '' AND ts >= ? "
        "GROUP BY operator",
        (start,),
    ).fetchall()
    return {str(r["operator"]): float(r["g"] or 0.0) / 3600.0 for r in rows}


def operator_failed_runs_today(conn: sqlite3.Connection) -> dict[str, int]:
    """Count failed runs today (UTC) for tasks attributed to an operator."""
    prefix = _today_utc_prefix()
    rows = conn.execute(
        "SELECT t.started_by AS op, COUNT(*) AS n FROM runs r "
        "JOIN tasks t ON t.project = r.project AND t.task_id = r.task_id "
        "WHERE r.status = 'failed' AND r.finished_at >= ? "
        "AND t.started_by IS NOT NULL AND t.started_by != '' "
        "GROUP BY t.started_by",
        (prefix,),
    ).fetchall()
    return {str(r["op"]): int(r["n"] or 0) for r in rows}


def operator_wall_hours_today(conn: sqlite3.Connection) -> dict[str, float]:
    """Sum wall seconds today (UTC) per operator: finished ``wall_sec`` + live running elapsed."""
    prefix = _today_utc_prefix()
    rows = conn.execute(
        "SELECT t.started_by AS op, SUM("
        "  CASE"
        "    WHEN r.finished_at IS NOT NULL AND r.finished_at >= ? THEN COALESCE(r.wall_sec, 0)"
        "    WHEN r.status = 'running' AND r.started_at IS NOT NULL AND r.started_at >= ?"
        "      THEN MAX(0, (julianday('now') - julianday(r.started_at)) * 86400.0)"
        "    ELSE 0"
        "  END"
        ") AS s "
        "FROM runs r "
        "JOIN tasks t ON t.project = r.project AND t.task_id = r.task_id "
        "WHERE t.started_by IS NOT NULL AND t.started_by != '' "
        "GROUP BY t.started_by",
        (prefix, prefix),
    ).fetchall()
    return {str(r["op"]): float(r["s"] or 0.0) / 3600.0 for r in rows}
