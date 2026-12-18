"""Projects hear when a run should end (task.started), when it runs late (task.overdue) and when a slot frees."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.helpers.rows import add_running_task, add_task
from tqdaemon import message_signals
from tqdaemon.db import open_db
from tqdaemon.notify import started_summary


def _started(db, run_id: int, minutes_ago: float) -> None:
    at = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()
    db.execute("UPDATE runs SET started_at = ? WHERE run_id = ?", (at, run_id))
    db.commit()


def _msgs(db, kind: str):
    return db.execute("SELECT title, summary, body FROM messages WHERE kind = ?", (kind,)).fetchall()


def test_started_summary_gives_the_expected_end_from_history_else_the_cap() -> None:
    now = time.mktime((2026, 12, 16, 10, 0, 0, 0, 0, -1))
    s = started_summary("release", 2 * 3600, 14400, now=now)
    assert s == "release. usually takes 2h00m00s; expected end ~2026-12-16 12:00"
    assert "ends by 2026-12-16 14:00 at the latest" in started_summary(None, None, 14400, now=now)
    assert started_summary(None, None, None, now=now) == "no earlier runs to go by and no wall-clock cap"


def test_a_run_past_one_and_a_half_times_its_usual_duration_is_reported_once(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    late = add_running_task(db, task_id="late", predicted_duration_sec=600)
    _started(db, late, 16)
    on_time = add_running_task(db, task_id="on_time", predicted_duration_sec=600)
    _started(db, on_time, 12)
    short = add_running_task(db, task_id="short", predicted_duration_sec=60)
    _started(db, short, 10)  # 10x its usual, but too short a task to report
    now = time.time()
    assert message_signals._overdue_runs(db, tmp_path, now) == 1
    message_signals._overdue_runs(db, tmp_path, now)  # same run: deduped
    (msg,) = _msgs(db, "task.overdue")
    assert msg["title"].startswith("late has run 16m") and "usually takes 10m00s" in msg["title"]
    assert msg["summary"] == "still running with no progress reported"
    db.close()


def test_limit_hit_says_when_the_first_running_task_should_end(tmp_path: Path, monkeypatch) -> None:
    db = open_db(tmp_path / "queue.db")
    monkeypatch.setattr(message_signals, "get_all_effective_project_limits", lambda conn, sp: {"p": {"max_tasks": 1}})
    run = add_running_task(db, task_id="busy", predicted_duration_sec=3600)
    _started(db, run, 30)
    add_task(db, task_id="next")
    now = time.time()
    expected = time.strftime("%Y-%m-%d %H:%M", time.localtime(now + 1800))
    assert message_signals._limit_hit(db, tmp_path, now) == 1
    (msg,) = _msgs(db, "project.limit_hit")
    assert msg["summary"].endswith(f"the first one is expected to end ~{expected}")
    db.close()


def test_no_running_history_means_no_guessed_time(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    add_running_task(db, task_id="fresh")
    assert message_signals.next_free_slot(db, "p", time.time()) == ""
    db.close()
