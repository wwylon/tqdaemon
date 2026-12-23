"""What happens to a task when its run has ended: the final status, and whether tq re-queues it at once.

The re-queue decision runs inside the transaction that finishes the run (``finalize_run_and_task(followup=...)``), so
waiters never see a "failed" that is about to be retried, and notifications and hooks can tell the two apart.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import NamedTuple

from tqdaemon import errors as tqerr
from tqdaemon._db_tasks import apply_cap_auto_retry, apply_transient_auto_retry, transition_task
from tqdaemon.failure_signature import classify_failure_signature
from tqdaemon.log_issues import extract_error_excerpt
from tqdaemon.logio import tail_log_lines
from tqdaemon.models import STATUS_FAILED, STATUS_INTERRUPTED, STATUS_QUEUED


class RunOutcome(NamedTuple):
    """How a run was recorded. ``status`` is the run's own status; the task is ``queued`` when ``requeued``."""

    status: str
    error_code: str | None
    requeued: bool = False


class Followup:
    """Automatic re-queue rule for one ended run. Call it with the open connection; it never commits."""

    def __init__(self, project: str, task_id: str, *, status: str, reason: str, signature: dict | None = None) -> None:
        self.project = project
        self.task_id = task_id
        self.status = status
        self.reason = reason  # cap | frozen_restart | transient
        self.signature = signature or {}
        self.requeued = False

    def __call__(self, conn: sqlite3.Connection) -> bool:
        if self.reason == "cap":
            self.requeued = apply_cap_auto_retry(conn, self.project, self.task_id, commit=False) == "queued"
        elif self.reason == "transient":
            self.requeued = (
                apply_transient_auto_retry(conn, self.project, self.task_id, signature=self.signature, commit=False)
                == "queued"
            )
        else:
            # F-325: guarded transition, so a disable/cancel made meanwhile is not overwritten.
            self.requeued = bool(
                transition_task(
                    conn,
                    self.project,
                    self.task_id,
                    to=STATUS_QUEUED,
                    from_=self.status,
                    last_error_code=None,
                    block_reason=None,
                )
            )
        return self.requeued


def followup_for(
    project: str,
    task_id: str,
    *,
    status: str,
    error_code: str | None,
    stop_reason: str | None,
    exit_code: int,
    log_path: str | Path | None = None,
) -> Followup | None:
    """The re-queue rule that applies to this ending, or None. Reads the log tail, so call it outside a transaction."""
    if stop_reason == "frozen_restart" and status == STATUS_INTERRUPTED:
        return Followup(project, task_id, status=status, reason="frozen_restart")
    if error_code == tqerr.RUN_CAP:
        return Followup(project, task_id, status=status, reason="cap")
    if status == STATUS_FAILED:
        # C-032: transient OOM/network -> re-queue when max_attempts allows.
        excerpt = extract_error_excerpt(tail_log_lines(log_path, 200))
        sig = classify_failure_signature(error_code=error_code, exit_code=exit_code, excerpt=excerpt)
        return Followup(project, task_id, status=status, reason="transient", signature=sig)
    return None


def emit_retrying(
    home: Path, project: str, task_id: str, *, status: str, run_id: int | None, error_code: str | None
) -> None:
    """Tell subscribers that a run ended but tq has already re-queued the task. Never raises."""
    from tqdaemon.messages import emit

    emit(
        home,
        "task.retrying",
        project,
        task_id=task_id,
        run_id=run_id,
        title=f"{task_id} {status}; tq re-queued it",
        summary=f"error: {error_code}" if error_code else "",
        dedupe_key=f"task.retrying:{task_id}:{run_id}",
        refs=[f"run:{run_id}"] if run_id else [],
    )
