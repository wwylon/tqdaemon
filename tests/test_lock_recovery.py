"""2026-12-04 master hang: a lock error must not leave a long-lived connection inside an open transaction.

A write that fails on "database is locked" leaves Python's implicit deferred transaction open. Once that connection
reads, its snapshot goes stale and every later write fails at once (SQLITE_BUSY_SNAPSHOT) until a rollback.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from tests.helpers.rows import add_task
from tqdaemon.config import DEFAULT_QUEUE_DIR, load_projects
from tqdaemon.db import open_db
from tqdaemon.health import compute_health, format_line
from tqdaemon.yaml_sync import _FAILED_YAML, _sync_project, clear_yaml_mtime_cache


def test_stale_snapshot_reproduces_instant_lock_errors(tmp_path: Path) -> None:
    """The failure mode itself, so the fixes below have a reason to exist."""
    p = tmp_path / "t.db"
    a, b = sqlite3.connect(p, timeout=0.2), sqlite3.connect(p, timeout=0.2)
    a.execute("PRAGMA journal_mode=WAL")
    a.execute("CREATE TABLE t(x)")
    a.commit()
    b.execute("BEGIN IMMEDIATE")
    b.execute("INSERT INTO t VALUES (1)")
    try:
        a.execute("UPDATE t SET x = 2")
    except sqlite3.OperationalError:
        pass
    b.commit()
    a.execute("SELECT COUNT(*) FROM t").fetchone()
    b.execute("INSERT INTO t VALUES (2)")
    b.commit()
    try:
        a.execute("INSERT INTO t VALUES (3)")
        raise AssertionError("expected a stale-snapshot failure")
    except sqlite3.OperationalError as exc:
        assert getattr(exc, "sqlite_errorname", "SQLITE_BUSY_SNAPSHOT") == "SQLITE_BUSY_SNAPSHOT"
    a.rollback()
    a.execute("INSERT INTO t VALUES (3)")  # a rollback is all it takes
    a.commit()


def test_sync_rolls_back_after_a_lock_error(tmp_path: Path) -> None:
    home, root = tmp_path / "home", tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    home.mkdir()
    (home / "projects.yaml").write_text(f"projects:\n  p:\n    root: {root.as_posix()}\n", encoding="utf-8")
    for name in ("a", "b"):
        (q / f"{name}.yaml").write_text(f"task_id: {name}\ncommand: python\n", encoding="utf-8")
    db = open_db(home / "queue.db")
    clear_yaml_mtime_cache()
    _FAILED_YAML.clear()
    db.execute("PRAGMA busy_timeout = 50")
    other = sqlite3.connect(home / "queue.db", timeout=1.0)
    other.execute("BEGIN IMMEDIATE")
    other.execute("UPDATE config SET value = value WHERE 0")
    try:
        _sync_project(db, load_projects(home)["p"], home=home)
    finally:
        other.commit()
        other.close()
    assert not db.in_transaction  # nothing pinned: the next sync and every other writer can proceed
    _sync_project(db, load_projects(home)["p"], home=home)
    assert {r[0] for r in db.execute("SELECT task_id FROM tasks WHERE project = 'p'")} == {"a", "b"}
    db.close()


def test_health_is_red_when_the_daemon_lives_but_does_not_answer(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    add_task(db, task_id="t", status="queued")
    assert compute_health(db, daemon_up=True, http_up=True)["level"] == "green"
    hung = compute_health(db, daemon_up=True, http_up=False)
    assert hung["level"] == "red" and "daemon not answering" in hung["summary"]
    assert "\U0001f50c" in format_line(hung) and "not answering" in format_line(hung, icons=False)
    assert compute_health(db, daemon_up=False, http_up=None)["summary"].startswith("daemon down")
    db.close()


def test_request_end_rolls_back_a_write_left_open(tmp_path: Path, caplog) -> None:
    import threading

    from tqdaemon.web.handler import Handler

    p = tmp_path / "t.db"
    w = sqlite3.connect(p)
    w.execute("CREATE TABLE t(x)")
    w.commit()
    w.execute("INSERT INTO t VALUES (1)")  # a route wrote and returned without commit
    tls = threading.local()
    tls.wconn = w
    fake = type("H", (), {"_tls": tls, "command": "POST", "path": "/api/x"})()  # type(self)._tls lookup
    with caplog.at_level("WARNING"):
        Handler._end_request_txns(fake)
    assert not w.in_transaction and "left a write transaction open" in caplog.text
    other = sqlite3.connect(p, timeout=0.2)
    other.execute("INSERT INTO t VALUES (2)")  # the lock is free again
    other.commit()
