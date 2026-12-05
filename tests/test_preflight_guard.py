"""F-324: a preflight failure only fails a task that is still waiting."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from tqdaemon import errors as tqerr
from tqdaemon import scheduler
from tqdaemon.config import Project
from tqdaemon.db import get_task, open_db


def _setup(tmp_path, monkeypatch, status: str, err: str):
    conn = open_db(tmp_path / "q.db")
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "INSERT INTO tasks (project, task_id, command, status, enqueued_at, updated_at, enabled) "
        "VALUES ('p','t','true',?,?,?,1)",
        (status, now, now),
    )
    conn.commit()

    class FakeRun(SimpleNamespace):
        def start(self, *, use_resume):
            return err

    monkeypatch.setattr(scheduler, "ActiveRun", lambda **kw: FakeRun(**kw))
    proj = Project(name="p", root=tmp_path, queue_dir=tmp_path / "q")
    return conn, proj


def test_waiting_task_stays_queued_with_its_block_code(tmp_path, monkeypatch) -> None:
    conn, proj = _setup(tmp_path, monkeypatch, "queued", "missing required path: /nope")
    row = get_task(conn, "p", "t")
    assert scheduler._start_local_run(conn, tmp_path, proj, row, ("p", "t"), False, 30.0) is None
    after = get_task(conn, "p", "t")
    assert after["status"] == "queued" and after["last_error_code"] == tqerr.BLOCK_REQUIRES_PATHS


def test_task_claimed_meanwhile_is_not_overwritten(tmp_path, monkeypatch) -> None:
    conn, proj = _setup(tmp_path, monkeypatch, "running", "command missing: /no/such")
    row = get_task(conn, "p", "t")
    assert scheduler._start_local_run(conn, tmp_path, proj, row, ("p", "t"), False, 30.0) is None
    after = get_task(conn, "p", "t")
    assert after["status"] == "running" and not after["last_error_code"]  # a worker owns it; untouched


def test_disabled_meanwhile_stays_disabled(tmp_path, monkeypatch) -> None:
    conn, proj = _setup(tmp_path, monkeypatch, "disabled", "command missing: /no/such")
    row = get_task(conn, "p", "t")
    scheduler._start_local_run(conn, tmp_path, proj, row, ("p", "t"), False, 30.0)
    assert get_task(conn, "p", "t")["status"] == "disabled"


def test_block_reason_is_not_written_onto_a_task_that_started_meanwhile(tmp_path, monkeypatch) -> None:
    """F-328: batched block reasons are flushed after the admit scan; a worker may have claimed the task since."""
    conn = open_db(tmp_path / "q.db")
    now = datetime.now(UTC).isoformat()
    for tid, status in (("waiting", "queued"), ("claimed", "running")):
        conn.execute(
            "INSERT INTO tasks (project, task_id, command, status, enqueued_at, updated_at, enabled) "
            "VALUES ('p',?,'true',?,?,?,1)",
            (tid, status, now, now),
        )
    conn.commit()
    scheduler._flush_pending_blocks(
        conn,
        [
            ("p", "waiting", tqerr.BLOCK_REQUIRES_PATHS, "needs /x"),
            ("p", "claimed", tqerr.BLOCK_REQUIRES_PATHS, "needs /x"),
        ],
    )
    assert get_task(conn, "p", "waiting")["block_reason"] == "needs /x"
    assert not get_task(conn, "p", "claimed")["block_reason"]
