"""Periodic detectors that turn queue state into project messages (throttled; called from the daemon tick).

Kinds produced here: ``run.progress_stalled``, ``task.overdue``, ``task.blocked_long``, ``project.limit_hit``, ``project.idle``,
``project.triage_failed``.
Event-driven kinds (task.*, spec.*, hint.*, project.renamed ...) are emitted where the event happens.
"""

from __future__ import annotations

import functools
import logging
import re
import time
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from tqdaemon import steer
from tqdaemon._fmt import fmt_duration
from tqdaemon._time import parse_iso
from tqdaemon.config import load_projects
from tqdaemon.db import get_config
from tqdaemon.eta import task_eta
from tqdaemon.jsonutil import parse_json_obj
from tqdaemon.messages import emit as emit_message
from tqdaemon.messages import reconcile_inbox_acks
from tqdaemon.project_limits import get_all_effective_project_limits, set_paths_from_projects
from tqdaemon.queries import dead_dependencies

log = logging.getLogger("tqdaemon.message_signals")

INTERVAL_SEC = 600.0
BLOCKED_LONG_HOURS = 6.0
OVERDUE_FACTOR = 1.5  # a run past this many times its usual duration is overdue
OVERDUE_MIN_SEC = 300.0  # tasks that usually take less are never reported overdue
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
    for fn in (_stalled_runs, _overdue_runs, _blocked_long, _limit_hit, _project_idle, _failed_triage, _gpu_hot):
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


def _overdue_runs(conn: Any, home: Path, now: float) -> int:
    """``task.overdue`` once per run that has run ``OVERDUE_FACTOR`` times longer than its usual (median) duration."""
    emit = functools.partial(emit_message, conn=conn)  # the tick's own connection: no extra writers

    n = 0
    rows = conn.execute(
        "SELECT r.run_id, r.project, r.task_id, r.started_at, r.progress_pct, t.predicted_duration_sec AS typical"
        " FROM runs r JOIN tasks t ON t.project = r.project AND t.task_id = r.task_id"
        " WHERE r.status = 'running' AND t.predicted_duration_sec >= ?",
        (OVERDUE_MIN_SEC,),
    ).fetchall()
    for r in rows:
        try:
            elapsed = now - parse_iso(r["started_at"]).timestamp()
        except (TypeError, ValueError):
            continue
        typical = float(r["typical"])
        if elapsed < OVERDUE_FACTOR * typical:
            continue
        pct = f" at {float(r['progress_pct']):.0f}%" if r["progress_pct"] is not None else " with no progress reported"
        emit(
            home,
            "task.overdue",
            r["project"],
            task_id=r["task_id"],
            run_id=r["run_id"],
            title=f"{r['task_id']} has run {fmt_duration(elapsed)}; it usually takes {fmt_duration(typical)}",
            summary=f"still running{pct}",
            body="The run is alive but much slower than its earlier runs. `tq tail` shows the log; "
            "`tq describe` shows its ETA. Stop it if it is stuck.",
            dedupe_key=f"task.overdue:{r['run_id']}",
        )
        n += 1
    return n


def next_free_slot(conn: Any, project: str, now: float) -> str:
    """When the project's earliest-finishing running task is expected to end ("YYYY-MM-DD HH:MM"), or "" if unknown."""
    finishes: list[float] = []
    for r in conn.execute("SELECT task_id FROM tasks WHERE project = ? AND status = 'running'", (project,)):
        eta = task_eta(conn, project, r["task_id"], now=now) or {}
        if eta.get("remaining_sec") is not None:
            finishes.append(now + float(eta["remaining_sec"]))
    if not finishes:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(min(finishes)))


def _reason_key(reason: str) -> str:
    """Stable key of a block reason: changing amounts ("RAM: 41.2 of 40 GiB") are the same reason."""
    if "(not found)" not in reason and "[" not in reason:  # dependency labels hold task ids: compare those exactly
        reason = re.sub(r"\d+(\.\d+)?", "#", reason)
    return f"{zlib.crc32(reason.encode('utf-8')):08x}"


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
    dead = {(d["project"], d["task_id"]): d for d in reversed(dead_dependencies(conn))} if rows else {}
    for r in rows:
        # Once per reason and waiting period: this used to repeat every hour for as long as the task waited.
        key = f"task.blocked_long:{r['task_id']}:{_reason_key(str(r['block_reason']))}"
        if conn.execute(
            "SELECT 1 FROM messages WHERE project = ? AND dedupe_key = ? AND last_ts >= ? LIMIT 1",
            (r["project"], key, r["waiting_since"]),
        ).fetchone():
            continue
        dep = dead.get((r["project"], r["task_id"]))
        emit(
            home,
            "task.blocked_long",
            r["project"],
            task_id=r["task_id"],
            title=f"{r['task_id']} has been waiting over {BLOCKED_LONG_HOURS:g} h",
            summary=str(r["block_reason"])[:200],
            body="`tq why` explains what it is waiting for."
            + (
                f" Its dependency {dep['dependency']} is {dep['state']}, so it will never start by itself: "
                f"`tq deps {r['project']} --dead` lists such tasks and can remove the dependency."
                if dep
                else ""
            )
            + (
                f" A running task of this project is expected to end ~{slot}; a slot may free then."
                if (slot := next_free_slot(conn, r["project"], now))
                else ""
            ),
            dedupe_key=key,
        )
        n += 1
    return n


def _gpu_hot(conn: Any, home: Path, now: float) -> int:
    """Projects with GPU tasks held by the thermal guard (``tq.block.thermal``): one message per project per hour."""
    rows = conn.execute(
        "SELECT project, COUNT(*) AS n, MAX(block_reason) AS reason FROM tasks "
        "WHERE status = 'queued' AND last_error_code = 'tq.block.thermal' GROUP BY project"
    ).fetchall()
    hour = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%dT%H")
    for r in rows:
        emit_message(
            home,
            "project.gpu_hot",
            r["project"],
            conn=conn,
            title=f"{r['project']}: {r['n']} GPU task(s) wait for the GPU to cool down",
            summary=str(r["reason"] or "")[:200],
            body="The thermal guard (`gpu_temp_max_c`) holds new GPU tasks while a GPU is too hot. They start on their own once it cools down.",
            dedupe_key=f"project.gpu_hot:{r['project']}:{hour}",
        )
    return len(rows)


TRIAGE_STATUSES = ("failed", "cancelled", "unknown")
TRIAGE_LIST_MAX = 30


def _failed_triage(conn: Any, home: Path, now: float) -> int:
    """Once per ISO week per project: ask it to triage failed/cancelled tasks older than ``triage_failed_after_days``."""
    emit = functools.partial(emit_message, conn=conn)  # the tick's own connection: no extra writers
    days = int(float(get_config(conn).get("triage_failed_after_days", 7) or 0))
    if days <= 0:
        return 0
    stamp = datetime.fromtimestamp(now, UTC)
    cutoff = (stamp - timedelta(days=days)).isoformat()
    year, week, _ = stamp.isocalendar()
    marks = ",".join("?" for _ in TRIAGE_STATUSES)
    rows = conn.execute(
        "SELECT project, task_id, status, last_error_code, COALESCE(finished_at, updated_at) AS ended FROM tasks "  # noqa: S608
        f"WHERE status IN ({marks}) AND enabled = 1 AND COALESCE(finished_at, updated_at) < ? "
        "ORDER BY project, ended",
        (*TRIAGE_STATUSES, cutoff),
    ).fetchall()
    by_project: dict[str, list[Any]] = {}
    for r in rows:
        by_project.setdefault(r["project"], []).append(r)
    for project, tasks in by_project.items():
        lines = [
            f"- `{project}/{r['task_id']}` {r['status']}"
            + (f" ({r['last_error_code']})" if r["last_error_code"] else "")
            + f", ended {str(r['ended'])[:10]}"
            for r in tasks[:TRIAGE_LIST_MAX]
        ]
        if len(tasks) > TRIAGE_LIST_MAX:
            lines.append(
                f"- ... and {len(tasks) - TRIAGE_LIST_MAX} more (`tq list --project {project} --status failed`)"
            )
        listed = ",".join(str(r["task_id"]) for r in tasks[:TRIAGE_LIST_MAX])
        body = (
            f"These tasks ended without success more than {days} days ago and are still in the queue:\n\n"
            + "\n".join(lines)
            + "\n\nFor each one, decide:\n"
            f"- **Archive** (no longer needed): `tq archive {project} --status {','.join(TRIAGE_STATUSES)} "
            f"--older-than {days}d --task-glob {listed} --dry-run` (drop the ids you keep), then the same without "
            "`--dry-run` (MCP: `archive_tasks`). This moves the YAML to `archive/` as well; a task that archive keeps (shared YAML, still a "
            "dependency) can be parked instead.\n"
            "- **Park** (keep for later): `tq patch <project/task_id> enabled=0`.\n"
            "- **Fix and rerun**: fix the cause, then `tq retry <project/task_id>`.\n\n"
            "`tq remove` alone is not enough: the YAML in the queue folder adds the task again on a later sync."
        )
        emit(
            home,
            "project.triage_failed",
            project,
            title=f"{project}: {len(tasks)} failed task(s) older than {days} days need triage",
            summary="archive, park or fix and retry each one",
            body=body,
            needs_reply=True,
            dedupe_key=f"project.triage_failed:{project}:{year}-W{week:02d}",
        )
    return len(by_project)


def _limit_hit(conn: Any, home: Path, now: float) -> int:
    from tqdaemon.messages import emit as _emit_raw

    emit = functools.partial(_emit_raw, conn=conn)  # the tick's own connection: no extra writers

    # F-401: the same set-aware limits admission uses (caps inherited from a project set were ignored).
    try:
        set_paths = set_paths_from_projects(load_projects(home))
    except Exception:  # noqa: BLE001 - a bad projects.yaml just means no set inheritance here
        set_paths = {}
    limits = get_all_effective_project_limits(conn, set_paths)
    boosted = {p: s for p, s in steer.load(conn).items() if s.level in steer.LIFTED}
    limits = steer.apply_all_limits(limits, boosted)  # a throttled project's one task is the operator's wish: no notice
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
                summary="queued tasks wait until a running one finishes"
                + (f"; the first one is expected to end ~{slot}" if (slot := next_free_slot(conn, p, now)) else ""),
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
