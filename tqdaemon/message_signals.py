"""Periodic detectors that turn queue state into project messages (throttled; called from the daemon tick).

Kinds produced here: ``run.progress_stalled``, ``task.blocked_long``, ``project.limit_hit``, ``project.idle``.
Event-driven kinds (task.*, spec.*, hint.*, project.renamed ...) are emitted where the event happens.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

log = logging.getLogger("tqdaemon.message_signals")

INTERVAL_SEC = 600.0
BLOCKED_LONG_HOURS = 6.0
_last_run = 0.0


def evaluate(conn: Any, home: Path, *, now: float | None = None, force: bool = False) -> int:
    """Run every detector at most once per ``INTERVAL_SEC``. Returns how many messages were emitted. Never raises."""
    global _last_run
    t = time.time() if now is None else now
    if not force and t - _last_run < INTERVAL_SEC:
        return 0
    _last_run = t
    total = 0
    for fn in (_stalled_runs, _blocked_long, _limit_hit, _project_idle):
        try:
            total += fn(conn, home, t)
        except Exception:  # noqa: BLE001 - one detector failing must not stop the others or the tick
            log.warning("message detector %s failed", fn.__name__, exc_info=True)
    return total


def _stalled_runs(conn: Any, home: Path, now: float) -> int:
    from tqdaemon.log_issues import progress_health
    from tqdaemon.messages import emit

    n = 0
    rows = conn.execute(
        "SELECT run_id, project, task_id, progress_pct, metrics_json FROM runs WHERE status = 'running'"
    ).fetchall()
    for r in rows:
        try:
            timing = (json.loads(r["metrics_json"] or "{}") or {}).get("_progress")
        except (ValueError, TypeError):
            continue
        health = progress_health(timing, r["progress_pct"], now)
        if not health.get("stalled"):
            continue
        age = int(health.get("age_sec") or 0)
        emit(
            home,
            "run.progress_stalled",
            r["project"],
            task_id=r["task_id"],
            run_id=r["run_id"],
            title=f"{r['task_id']}: progress has not moved for {age // 60} min",
            summary=f"at {float(r['progress_pct'] or 0):.0f}%; the run is still alive",
            body="Progress is later than 3x its usual interval. `tq tail` shows the log; stop and retry if it is hung.",
            dedupe_key=f"run.progress_stalled:{r['run_id']}",
        )
        n += 1
    return n


def _blocked_long(conn: Any, home: Path, now: float) -> int:
    from tqdaemon.messages import emit

    cutoff = (datetime.fromtimestamp(now, UTC) - timedelta(hours=BLOCKED_LONG_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    n = 0
    rows = conn.execute(
        "SELECT project, task_id, block_reason, enqueued_at FROM tasks WHERE status = 'queued' AND enabled = 1"
        " AND enqueued_at < ? AND COALESCE(block_reason, '') != '' LIMIT 50",
        (cutoff,),
    ).fetchall()
    for r in rows:
        emit(
            home,
            "task.blocked_long",
            r["project"],
            task_id=r["task_id"],
            title=f"{r['task_id']} has been waiting over {BLOCKED_LONG_HOURS:g} h",
            summary=str(r["block_reason"])[:200],
            body="`tq why` explains what it is waiting for.",
            dedupe_key=f"task.blocked_long:{r['task_id']}",
        )
        n += 1
    return n


def _limit_hit(conn: Any, home: Path, now: float) -> int:
    from tqdaemon.messages import emit
    from tqdaemon.project_limits import get_effective_project_limits

    n = 0
    projects = [
        r["project"]
        for r in conn.execute("SELECT DISTINCT project FROM tasks WHERE status = 'queued' AND enabled = 1").fetchall()
    ]
    for p in projects:
        cap = int((get_effective_project_limits(conn, p, None) or {}).get("max_tasks", 0) or 0)
        if cap <= 0:
            continue
        running = conn.execute("SELECT COUNT(*) FROM tasks WHERE project = ? AND status = 'running'", (p,)).fetchone()[
            0
        ]
        if running >= cap:
            emit(
                home,
                "project.limit_hit",
                p,
                title=f"{p}: max_tasks={cap} reached, more tasks are queued",
                summary="queued tasks wait until a running one finishes",
                body="Raise the limit with `tq limits` / the project settings if this is not intended.",
                dedupe_key=f"project.limit_hit:{p}:{cap}",
            )
            n += 1
    return n


def _project_idle(conn: Any, home: Path, now: float) -> int:
    """A project whose last run finished within the interval and has nothing queued or running."""
    from tqdaemon.messages import emit

    since = (datetime.fromtimestamp(now, UTC) - timedelta(seconds=INTERVAL_SEC * 2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    n = 0
    for r in conn.execute("SELECT DISTINCT project FROM runs WHERE finished_at >= ?", (since,)).fetchall():
        p = r["project"]
        busy = conn.execute(
            "SELECT 1 FROM tasks WHERE project = ? AND status IN ('queued', 'running') AND enabled = 1 LIMIT 1", (p,)
        ).fetchone()
        if busy:
            continue
        emit(
            home,
            "project.idle",
            p,
            title=f"{p}: nothing left to run",
            summary="no queued or running tasks",
            dedupe_key=f"project.idle:{p}:{since[:13]}",
        )
        n += 1
    return n
