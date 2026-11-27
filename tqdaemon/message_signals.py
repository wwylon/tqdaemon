"""Periodic detectors that turn queue state into project messages (throttled; called from the daemon tick).

Kinds produced here: ``run.progress_stalled``, ``task.blocked_long``, ``project.limit_hit``, ``project.idle``.
Event-driven kinds (task.*, spec.*, hint.*, project.renamed ...) are emitted where the event happens.
"""

from __future__ import annotations

import functools
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from tqdaemon.config import load_projects
from tqdaemon.jsonutil import parse_json_obj
from tqdaemon.messages import reconcile_inbox_acks
from tqdaemon.project_limits import get_all_effective_project_limits, set_paths_from_projects

log = logging.getLogger("tqdaemon.message_signals")

INTERVAL_SEC = 600.0
BLOCKED_LONG_HOURS = 6.0
_last_run = 0.0  # monotonic clock (F-401: a wall-clock jump backwards used to silence detectors for its length)


def evaluate(conn: Any, home: Path, *, now: float | None = None, force: bool = False) -> int:
    """Run every detector at most once per ``INTERVAL_SEC``. Returns how many messages were emitted. Never raises."""
    global _last_run
    t = time.time() if now is None else now
    gate = time.monotonic() if now is None else now
    if not force and _last_run and gate - _last_run < INTERVAL_SEC:
        return 0
    _last_run = gate
    total = 0
    for fn in (_stalled_runs, _blocked_long, _limit_hit, _project_idle):
        try:
            total += fn(conn, home, t)
        except Exception:
            log.warning("message detector %s failed", fn.__name__, exc_info=True)
    try:
        reconcile_inbox_acks(conn)  # a mailbox file the project closed acks its message
    except Exception:  # housekeeping must not stop the tick (logged)
        log.warning("inbox ack reconcile failed", exc_info=True)
    return total


def _stalled_runs(conn: Any, home: Path, now: float) -> int:
    from tqdaemon.log_issues import progress_health
    from tqdaemon.messages import emit as _emit_raw

    emit = functools.partial(_emit_raw, conn=conn)  # the tick's own connection: no extra writers

    n = 0
    rows = conn.execute(
        "SELECT run_id, project, task_id, progress_pct, metrics_json FROM runs WHERE status = 'running'"
    ).fetchall()
    for r in rows:
        timing = parse_json_obj(r["metrics_json"]).get("_progress")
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
    from tqdaemon.messages import emit as _emit_raw

    emit = functools.partial(_emit_raw, conn=conn)  # the tick's own connection: no extra writers

    cutoff = (datetime.fromtimestamp(now, UTC) - timedelta(hours=BLOCKED_LONG_HOURS)).isoformat()
    n = 0
    # F-331: waiting since = the later of "enqueued" and "last run finished" (enqueued_at survives a retry, so a task
    # retried after days used to read as blocked for 6 h at once); oldest first so LIMIT 50 is stable.
    rows = conn.execute(
        "SELECT project, task_id, block_reason, waiting_since FROM ("
        " SELECT t.project, t.task_id, t.block_reason,"
        "  MAX(t.enqueued_at, COALESCE((SELECT MAX(r.finished_at) FROM runs r"
        "   WHERE r.project = t.project AND r.task_id = t.task_id), '')) AS waiting_since"
        " FROM tasks t WHERE t.status = 'queued' AND t.enabled = 1 AND COALESCE(t.block_reason, '') != '')"
        " WHERE waiting_since < ? ORDER BY waiting_since LIMIT 50",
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
    from tqdaemon.messages import emit as _emit_raw

    emit = functools.partial(_emit_raw, conn=conn)  # the tick's own connection: no extra writers

    # F-401: the same set-aware limits admission uses (caps inherited from a project set were ignored).
    try:
        set_paths = set_paths_from_projects(load_projects(home))
    except Exception:  # noqa: BLE001 - a bad projects.yaml just means no set inheritance here
        set_paths = {}
    limits = get_all_effective_project_limits(conn, set_paths)
    n = 0
    projects = [
        r["project"]
        for r in conn.execute("SELECT DISTINCT project FROM tasks WHERE status = 'queued' AND enabled = 1").fetchall()
    ]
    # F-331: one GROUP BY instead of a COUNT per project.
    running_by_project = {
        r["project"]: int(r["n"])
        for r in conn.execute("SELECT project, COUNT(*) AS n FROM tasks WHERE status = 'running' GROUP BY project")
    }
    for p in projects:
        cap = int((limits.get(p) or {}).get("max_tasks", 0) or 0)
        if cap <= 0:
            continue
        running = running_by_project.get(p, 0)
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
    from tqdaemon.messages import emit as _emit_raw

    emit = functools.partial(_emit_raw, conn=conn)  # the tick's own connection: no extra writers

    since = (datetime.fromtimestamp(now, UTC) - timedelta(seconds=INTERVAL_SEC * 2)).isoformat()
    n = 0
    # F-331: key the dedupe on the last finished run, not on the hour of a 20-minute window (which sent the same
    # idle event twice and swallowed a genuinely new idle period in the same hour). `stopped` restarts by itself,
    # so it counts as work still to do.
    for r in conn.execute(
        "SELECT project, MAX(run_id) AS last_run FROM runs WHERE finished_at >= ? GROUP BY project", (since,)
    ).fetchall():
        p = r["project"]
        busy = conn.execute(
            "SELECT 1 FROM tasks WHERE project = ? AND status IN ('queued', 'running', 'stopped') AND enabled = 1 LIMIT 1",
            (p,),
        ).fetchone()
        if busy:
            continue
        emit(
            home,
            "project.idle",
            p,
            title=f"{p}: nothing left to run",
            summary="no queued or running tasks",
            dedupe_key=f"project.idle:{p}:{r['last_run']}",
        )
        n += 1
    return n
