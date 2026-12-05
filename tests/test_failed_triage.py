"""Weekly project.triage_failed: ask a project to archive, park or retry its old failed tasks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.helpers.rows import add_task
from tqdaemon import message_signals
from tqdaemon.archive import archive_tasks
from tqdaemon.db import open_db, set_config

TRIAGE = message_signals.TRIAGE_STATUSES


def _ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def _setup(tmp_path: Path):
    db = open_db(tmp_path / "queue.db")
    add_task(db, task_id="old_fail", status="failed", finished_at=_ago(10), last_error_code="tq.run.nonzero")
    add_task(db, task_id="old_cancel", status="cancelled", finished_at=_ago(9))
    add_task(db, task_id="new_fail", status="failed", finished_at=_ago(1))
    add_task(db, task_id="parked", status="failed", finished_at=_ago(20), enabled=0)
    add_task(db, task_id="done", status="completed", finished_at=_ago(30))
    return db


def _msgs(db):
    return db.execute("SELECT kind, severity, needs_reply, body, count FROM messages").fetchall()


def test_lists_only_old_enabled_failures_once_per_week(tmp_path: Path) -> None:
    db = _setup(tmp_path)
    now = datetime.now(UTC).timestamp()
    assert message_signals._failed_triage(db, tmp_path, now) == 1
    message_signals._failed_triage(db, tmp_path, now)  # same week: deduped
    (msg,) = _msgs(db)
    assert (msg["kind"], msg["severity"], msg["needs_reply"], msg["count"]) == ("project.triage_failed", "action", 1, 2)
    assert "p/old_fail" in msg["body"] and "p/old_cancel" in msg["body"]
    assert "p/new_fail" not in msg["body"] and "p/parked" not in msg["body"] and "p/done" not in msg["body"]
    assert "tq archive p --status failed,cancelled,unknown --older-than 7d --task-glob" in msg["body"]
    glob = msg["body"].split("--task-glob ", 1)[1].split(" ", 1)[0]
    preview = archive_tasks(db, {}, home=tmp_path, older_than_days=7, statuses=TRIAGE, task_glob=glob, dry_run=True)
    assert sorted(t["task_id"] for t in preview["tasks"]) == ["old_cancel", "old_fail"]
    message_signals._failed_triage(db, tmp_path, now + 7 * 86400)  # next week: asked again
    assert len(_msgs(db)) == 2
    db.close()


def test_off_or_nothing_old_sends_nothing(tmp_path: Path) -> None:
    db = _setup(tmp_path)
    set_config(db, "triage_failed_after_days", 0)
    assert message_signals._failed_triage(db, tmp_path, datetime.now(UTC).timestamp()) == 0
    set_config(db, "triage_failed_after_days", 30)
    assert message_signals._failed_triage(db, tmp_path, datetime.now(UTC).timestamp()) == 0
    assert _msgs(db) == []
    db.close()
