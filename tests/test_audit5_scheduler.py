"""Audit round 5: scheduler admission fixes."""

from __future__ import annotations

from types import SimpleNamespace

from tqdaemon import scheduler


def test_f371_caps_enforced_with_empty_queue(monkeypatch, tmp_path) -> None:
    import tqdaemon.admit_context as ac

    snap = [{"project": "a", "task_id": str(i)} for i in range(3)]
    monkeypatch.setattr(ac, "load_fairshare_candidates", lambda *a, **k: ([], {}, {}, {}, snap))
    monkeypatch.setattr(
        scheduler._OccupancyState,
        "from_snapshot",
        classmethod(lambda cls, occ: SimpleNamespace(n_running=3, n_running_by_proj={"a": 3})),
    )
    seen: list = []
    monkeypatch.setattr(scheduler, "_enforce_excess_running", lambda *a, **k: seen.append(a))
    req = scheduler.AdmitRequest(None, tmp_path, {}, {}, {}, {"max_running_tasks": 2}, 30.0, False)
    scheduler._local_admit_queued_body(req, _pending_blocks=[])
    assert seen, "excess-running enforcement skipped when nothing is queued"
    assert seen[0][4] == 2 and seen[0][5] == 3


def test_f390_stopped_task_past_max_attempts_is_failed(tmp_path) -> None:
    from tests.helpers.rows import add_task
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "q.db")
    add_task(db, "p", "t", status="stopped")
    db.commit()
    scheduler._mark_attempts_exhausted(db, [("p", "t")])
    assert db.execute("SELECT status FROM tasks WHERE task_id='t'").fetchone()[0] == "failed"


def test_f400_failed_bookkeeping_rolls_back(tmp_path, monkeypatch) -> None:
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "q.db")
    db.execute("INSERT INTO config (key, value) VALUES ('x', '1')")

    def boom(conn, pending):
        raise RuntimeError("x")

    monkeypatch.setattr(scheduler, "_flush_pending_blocks", boom)
    monkeypatch.setattr(scheduler, "_local_admit_queued_body", lambda *a, **k: None)
    scheduler._local_admit_queued(db, tmp_path, {}, {}, {}, {}, 30.0, False)
    assert not db.in_transaction  # the caller's half-done write is not left holding the lock


def test_f396_claim_clears_a_stale_stop_request(tmp_path) -> None:
    from tests.helpers.rows import add_task
    from tqdaemon._db_tasks import claim_task_running
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "q.db")
    add_task(db, "p", "t", status="queued")
    db.execute("UPDATE tasks SET stop_requested = 1")
    db.commit()
    assert claim_task_running(db, "p", "t")
    assert db.execute("SELECT stop_requested FROM tasks").fetchone()[0] == 0


def test_f397_batch_retry_resets_max_attempts_like_single_retry(tmp_path) -> None:
    from tests.helpers.rows import add_run, add_task
    from tqdaemon._db_tasks import retry_tasks_batch
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "q.db")
    add_task(db, "p", "t", status="failed")
    db.execute("UPDATE tasks SET max_attempts = 1")
    add_run(db, "p", "t", status="failed")
    db.commit()
    out = retry_tasks_batch(db, [("p", "t")])
    assert out["requeued"] == ["p/t"], out
