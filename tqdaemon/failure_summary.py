"""Failure summary: tasks that are failed right now, grouped by error code.

Feeds the queue panel's "top failures" strip; "retry all with this code" posts the listed
task ids to ``/api/tasks/retry-batch`` (no extra write route).
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

# Per-code cap on returned task ids (the count stays exact).
_MAX_TASKS_PER_CODE = 500


def failure_summary(
    conn: sqlite3.Connection,
    *,
    hours: float = 24.0,
    project: str | None = None,
    projects: list[str] | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Currently failed/unknown tasks that ended in the last ``hours``, grouped by error code.

    The code is the task's ``last_error_code``, else its last run's ``error_category``, else
    ``"exit"`` (a plain non-zero exit). Groups are ordered by count, largest first.
    """
    cutoff = (datetime.now(UTC) - timedelta(hours=max(0.0, float(hours)))).strftime("%Y-%m-%dT%H:%M:%S")
    where = ["t.status IN ('failed', 'unknown')", "t.enabled = 1"]
    params: list[Any] = []
    if project:
        where.append("t.project = ?")
        params.append(project)
    elif projects is not None:
        if not projects:
            return {"hours": hours, "total": 0, "codes": []}
        where.append(f"t.project IN ({','.join('?' * len(projects))})")
        params.extend(projects)
    rows = conn.execute(
        "SELECT t.project, t.task_id, "  # noqa: S608 - placeholders only
        "COALESCE(NULLIF(t.last_error_code, ''), NULLIF(r.error_category, ''), 'exit') AS code, "
        "COALESCE(r.finished_at, t.finished_at, t.updated_at, '') AS ended_at "
        "FROM tasks t LEFT JOIN runs r ON r.run_id = t.last_run_id "
        f"WHERE {' AND '.join(where)} ORDER BY ended_at DESC",
        params,
    ).fetchall()
    groups: dict[str, dict[str, Any]] = {}
    total = 0
    for r in rows:
        # ISO strings compare lexically; a 'Z'/offset suffix does not change the prefix order.
        if str(r["ended_at"])[:19] < cutoff:
            continue
        total += 1
        g = groups.setdefault(r["code"], {"code": r["code"], "count": 0, "tasks": [], "projects": set(), "last": ""})
        g["count"] += 1
        if len(g["tasks"]) < _MAX_TASKS_PER_CODE:
            g["tasks"].append(f"{r['project']}/{r['task_id']}")
        g["projects"].add(r["project"])
        g["last"] = max(g["last"], str(r["ended_at"]))
    codes = sorted(groups.values(), key=lambda g: (-g["count"], g["code"]))[: max(1, int(limit))]
    for g in codes:
        g["projects"] = sorted(g["projects"])
    return {"hours": hours, "total": total, "codes": codes}
