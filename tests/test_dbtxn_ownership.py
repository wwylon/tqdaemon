"""R1 (code health 2026-12-21): write_transaction never discards a caller's pending writes."""

from __future__ import annotations

import logging
import sqlite3

import pytest

import tqdaemon._db_tasks as dbt
from tests.helpers.rows import add_task
from tqdaemon.db import claim_and_insert_local_run, open_db, retry_task, retry_tasks_batch
from tqdaemon.dbtxn import write_transaction


def _conn(tmp_path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "t.db")
    conn.execute("CREATE TABLE t (v INTEGER)")
    conn.commit()
    return conn


def _values(tmp_path) -> list[int]:
    other = sqlite3.connect(tmp_path / "t.db")
    try:
        return sorted(r[0] for r in other.execute("SELECT v FROM t"))
    finally:
        other.close()


def test_pending_caller_write_is_committed_not_lost(tmp_path, caplog) -> None:
    conn = _conn(tmp_path)
    conn.execute("INSERT INTO t VALUES (1)")  # implicit transaction left open by the caller
    assert conn.in_transaction
    with caplog.at_level(logging.WARNING, logger="tqdaemon.dbtxn"), write_transaction(conn):
        conn.execute("INSERT INTO t VALUES (2)")
    assert _values(tmp_path) == [1, 2]
    assert "test_dbtxn_ownership.py" in caplog.text


def test_error_inside_rolls_back_only_its_own_writes(tmp_path) -> None:
    conn = _conn(tmp_path)
    conn.execute("INSERT INTO t VALUES (1)")
    with pytest.raises(RuntimeError), write_transaction(conn):
        conn.execute("INSERT INTO t VALUES (2)")
        raise RuntimeError("boom")
    assert not conn.in_transaction
    assert _values(tmp_path) == [1]


def test_success_commits(tmp_path) -> None:
    conn = _conn(tmp_path)
    with write_transaction(conn):
        conn.execute("INSERT INTO t VALUES (3)")
    assert not conn.in_transaction
    assert _values(tmp_path) == [3]


def test_claim_and_insert_keeps_caller_write(tmp_path) -> None:
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "a")
    add_task(conn, "p", "b")
    conn.commit()
    conn.execute("UPDATE tasks SET block_reason = 'kept' WHERE task_id = 'b'")  # pending, uncommitted
    run_id = claim_and_insert_local_run(conn, "p", "a", str(tmp_path / "a.log"))
    assert run_id
    other = open_db(tmp_path / "q.db")
    assert other.execute("SELECT block_reason FROM tasks WHERE task_id = 'b'").fetchone()[0] == "kept"
    assert other.execute("SELECT status FROM tasks WHERE task_id = 'a'").fetchone()[0] == "running"


def test_batch_retry_keeps_caller_write_and_commits_batch(tmp_path) -> None:
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "a", status="failed")
    add_task(conn, "p", "b")
    conn.commit()
    conn.execute("UPDATE tasks SET block_reason = 'sentinel' WHERE task_id = 'b'")
    out = retry_tasks_batch(conn, [("p", "a")])
    assert out["requeued"] == ["p/a"]
    assert not conn.in_transaction
    other = open_db(tmp_path / "q.db")
    assert other.execute("SELECT block_reason FROM tasks WHERE task_id = 'b'").fetchone()[0] == "sentinel"
    assert other.execute("SELECT status FROM tasks WHERE task_id = 'a'").fetchone()[0] == "queued"


def test_batch_retry_failure_rolls_back_batch_but_keeps_caller_write(tmp_path, monkeypatch) -> None:
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "a", status="failed")
    add_task(conn, "p", "c", status="failed")
    add_task(conn, "p", "b")
    conn.commit()
    conn.execute("UPDATE tasks SET block_reason = 'sentinel' WHERE task_id = 'b'")
    real = dbt._requeue_row

    def flaky(c, project, task_id, **kw):
        if task_id == "c":
            raise sqlite3.OperationalError("disk I/O error")
        return real(c, project, task_id, **kw)

    monkeypatch.setattr(dbt, "_requeue_row", flaky)
    with pytest.raises(sqlite3.OperationalError):
        retry_tasks_batch(conn, [("p", "a"), ("p", "c")])
    other = open_db(tmp_path / "q.db")
    assert other.execute("SELECT block_reason FROM tasks WHERE task_id = 'b'").fetchone()[0] == "sentinel"
    assert other.execute("SELECT status FROM tasks WHERE task_id = 'a'").fetchone()[0] == "failed"


def test_retry_records_dependent_stop_with_the_requeue(tmp_path, monkeypatch) -> None:
    """R3: a failure writing the control file still leaves the stop recorded for the tick to act on."""
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "up", status="completed")
    add_task(conn, "p", "down", status="running", depends_on='["up"]')
    conn.commit()

    def broken(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(dbt, "write_control_action", broken)
    assert retry_task(conn, "p", "up", home=tmp_path)
    other = open_db(tmp_path / "q.db")
    up = other.execute("SELECT status FROM tasks WHERE task_id = 'up'").fetchone()[0]
    down = other.execute("SELECT stop_requested, last_error_code FROM tasks WHERE task_id = 'down'").fetchone()
    assert up == "queued"
    assert down[0] == 1
    assert down[1] == "tq.stop.deps"


def test_retry_keeps_or_dependent_running_when_another_peer_is_complete(tmp_path) -> None:
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "a", status="completed")
    add_task(conn, "p", "b", status="completed")
    add_task(conn, "p", "down", status="running", depends_on_any='["a", "b"]')
    conn.commit()
    out = retry_tasks_batch(conn, [("p", "a")], home=tmp_path)
    assert out["requeued"] == ["p/a"]
    assert conn.execute("SELECT stop_requested FROM tasks WHERE task_id = 'down'").fetchone()[0] == 0


def test_retry_does_not_overwrite_a_user_stop(tmp_path) -> None:
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "up", status="completed")
    add_task(conn, "p", "down", status="running", depends_on='["up"]', stop_requested=1, last_error_code="tq.stop.user")
    conn.commit()
    assert retry_task(conn, "p", "up", home=tmp_path)
    assert conn.execute("SELECT last_error_code FROM tasks WHERE task_id = 'down'").fetchone()[0] == "tq.stop.user"
