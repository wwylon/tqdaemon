"""Windows clean stop: the CLI asks through a file, the daemon acknowledges by removing it."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from tqdaemon import stop_request


def test_watcher_acknowledges_a_request_for_this_process(tmp_path: Path) -> None:
    stopped = threading.Event()
    stop_request.watch(tmp_path, stopped.set, poll_sec=0.02)
    assert stop_request.ask_to_stop(tmp_path, os.getpid(), timeout_sec=5)
    assert stopped.wait(5)
    assert not stop_request.request_path(tmp_path).exists()


def test_request_for_an_earlier_daemon_is_dropped(tmp_path: Path) -> None:
    stop_request.request_path(tmp_path).write_text("1", encoding="ascii")
    assert not stop_request.take_request(tmp_path, 2)
    assert not stop_request.request_path(tmp_path).exists()


def test_unanswered_request_is_withdrawn(tmp_path: Path) -> None:
    assert not stop_request.ask_to_stop(tmp_path, 12345, timeout_sec=0.2)
    assert not stop_request.request_path(tmp_path).exists()


def test_windows_stop_kills_only_a_daemon_that_does_not_answer(tmp_path: Path, monkeypatch, capsys) -> None:
    from tqdaemon import _cli_admin

    killed: list[int] = []
    answered = [True, False]
    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setattr(_cli_admin, "_daemon_running", lambda _h: 4242)
    monkeypatch.setattr(_cli_admin, "_tell_projects", lambda *_a: None)
    monkeypatch.setattr(stop_request, "ask_to_stop", lambda _h, _p: answered.pop(0))
    monkeypatch.setattr("os.kill", lambda pid, _sig: killed.append(pid))
    assert _cli_admin.cmd_stop_daemon(tmp_path, force=True) == 0
    assert not killed and "shutting down" in capsys.readouterr().out
    assert _cli_admin.cmd_stop_daemon(tmp_path, force=True) == 0
    assert killed == [4242] and "Killed daemon" in capsys.readouterr().out


def test_shutdown_requeues_only_tasks_nobody_asked_to_stop(tmp_path: Path) -> None:
    from tests.helpers.rows import add_task
    from tqdaemon import daemon
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "q.db")
    add_task(db, task_id="plain", status="running")
    add_task(db, task_id="asked", status="running")
    db.execute("UPDATE tasks SET stop_requested = 1 WHERE task_id = 'asked'")
    keys = [tuple(r) for r in db.execute("SELECT project, task_id FROM tasks ORDER BY task_id")]
    wanted = daemon._keys_to_requeue(db, dict.fromkeys(keys))
    db.execute("UPDATE tasks SET status = 'interrupted'")
    daemon._requeue_after_shutdown(db, wanted)
    status = dict(db.execute("SELECT task_id, status FROM tasks").fetchall())
    assert status == {"plain": "queued", "asked": "interrupted"}
    db.close()


def test_a_locked_database_does_not_abort_the_shutdown(tmp_path: Path, capsys) -> None:
    import sqlite3

    from tests.helpers.rows import add_task
    from tqdaemon import daemon
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "q.db")
    add_task(db, task_id="t", status="interrupted")
    db.commit()
    db.execute("PRAGMA busy_timeout = 20")
    other = sqlite3.connect(tmp_path / "q.db")
    other.execute("BEGIN IMMEDIATE")
    key = tuple(db.execute("SELECT project, task_id FROM tasks").fetchone())
    daemon._requeue_after_shutdown(db, [key])
    other.rollback()
    other.close()
    assert not db.in_transaction and "could not re-queue" in capsys.readouterr().err
    db.close()
