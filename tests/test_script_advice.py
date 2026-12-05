"""advice.no_progress / advice.not_restartable after long runs."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.rows import add_run, add_task
from tqdaemon import messages
from tqdaemon.db import open_db
from tqdaemon.notify import emit_task_notify


def _kinds(tmp_path: Path, *, exit_code=-1, progress=None, wall=3600, error=None, by="user", reason="x", via=None):
    home = tmp_path / "h"
    home.mkdir()
    db = open_db(home / "queue.db")
    add_task(db)
    run_id = add_run(db, status="interrupted")
    db.execute(
        "UPDATE runs SET exit_code=?, progress_pct=?, wall_sec=?, last_error_code=?, stopped_by=?, stop_reason=?, "
        "finished_at=started_at WHERE run_id=?",
        (exit_code, progress, wall, error, by, reason, run_id),
    )
    db.commit()
    for _ in range(2):  # the second call is deduped
        if via:
            via(home, run_id)
        else:
            messages.emit_script_advice(home, "p", "t", run_id)
    out = sorted(r[0] for r in db.execute("SELECT kind FROM messages WHERE kind LIKE 'advice.%'"))
    db.close()
    return out


def test_long_unclean_stop_without_progress_gets_both(tmp_path: Path) -> None:
    assert _kinds(tmp_path) == ["advice.no_progress", "advice.not_restartable"]


def test_short_run_gets_nothing(tmp_path: Path) -> None:
    assert _kinds(tmp_path, wall=600) == []


def test_only_stops_that_asked_to_suspend_are_blamed(tmp_path: Path) -> None:
    cases = {
        "coop": ({"exit_code": 75}, []),
        "hard": ({"error": "tq.stop.killed"}, []),
        "orphan": ({"by": "tq", "reason": "orphan"}, []),
        "failed": ({"by": None, "reason": None, "exit_code": 1}, []),
        "cap": ({"by": "tq", "reason": "wall_clock_cap"}, ["advice.not_restartable"]),
        "limit": ({"by": "tq", "reason": "over_limit"}, ["advice.not_restartable"]),
    }
    for name, (kw, expected) in cases.items():
        (tmp_path / name).mkdir()
        assert _kinds(tmp_path / name, progress=50.0, **kw) == expected, name


def test_terminal_notification_sends_the_advice(tmp_path: Path) -> None:
    def via(home: Path, run_id: int) -> None:
        emit_task_notify(
            home,
            project="p",
            task_id="t",
            status="interrupted",
            run_id=run_id,
            exit_code=-1,
            last_error_code=None,
            notify_url=None,
            started_by=None,
            cfg={"toast_notifications": False},
        )

    assert _kinds(tmp_path, via=via) == ["advice.no_progress", "advice.not_restartable"]
