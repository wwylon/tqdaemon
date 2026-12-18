"""Timeline forecast must model exclusive drain like the live scheduler."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tqdaemon import timeline_forecast as tf
from tqdaemon.db import open_db

NOW = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)


def _task(
    db,
    project: str,
    task_id: str,
    *,
    status: str = "queued",
    priority: int = 0,
    exclusive: bool = False,
    exclusive_project: bool = False,
    enqueued_at: str | None = None,
) -> None:
    now = NOW.isoformat()
    db.execute(
        "INSERT INTO tasks (project, task_id, command, status, priority, enqueued_at, updated_at, "
        "enabled, depends_on, exclusive, exclusive_project, resources) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            project,
            task_id,
            "python",
            status,
            priority,
            enqueued_at or now,
            now,
            1,
            json.dumps([]),
            int(exclusive),
            int(exclusive_project),
            json.dumps({"cpu_cores": 1, "ram_gib": 1.0}),
        ),
    )
    db.commit()


def _hist(db, project: str, tid: str, secs: float) -> None:
    base = NOW - timedelta(days=2)
    db.execute(
        "INSERT INTO runs (project, task_id, started_at, finished_at, status) VALUES (?,?,?,?,?)",
        (project, tid, base.isoformat(), (base + timedelta(seconds=secs)).isoformat(), "completed"),
    )
    db.commit()


def _running(db, project: str, tid: str, *, started: datetime, priority: int = 0) -> None:
    _task(db, project, tid, status="running", priority=priority)
    db.execute(
        "INSERT INTO runs (project, task_id, started_at, status) VALUES (?,?,?,?)",
        (project, tid, started.isoformat(), "running"),
    )
    db.commit()


def _overlap_at_t0(bars: list[dict]) -> list[dict]:
    return [b for b in bars if float(b.get("start_sec", 0)) <= 0.5 and float(b.get("end_sec", 0)) > 0]


def test_top_exclusive_drains_while_waiting(tmp_path: Path) -> None:
    """High-prio exclusive waiting for a running task must block other queued admits in the forecast."""
    db = open_db(tmp_path / "q.db")
    _hist(db, "p", "runner", 600)
    _hist(db, "p", "excl", 300)
    _hist(db, "p", "a", 300)
    _hist(db, "p", "b", 300)
    _running(db, "p", "runner", started=NOW - timedelta(seconds=100), priority=10)
    _task(db, "p", "excl", priority=90, exclusive=True)
    _task(db, "p", "a", priority=50)
    _task(db, "p", "b", priority=40)

    data = tf.forecast_timeline(db, hours=4, now=NOW, project="p")
    at0 = _overlap_at_t0(data["bars"])
    assert len(at0) == 1
    assert at0[0]["task_id"] == "runner"

    by_id = {b["task_id"]: b for b in data["bars"]}
    assert "excl" in by_id
    assert by_id["excl"]["start_sec"] >= by_id["runner"]["end_sec"] - 1e-6
    for tid in ("a", "b"):
        assert tid in by_id
        assert by_id[tid]["start_sec"] >= by_id["excl"]["end_sec"] - 1e-6


def test_lower_prio_exclusive_does_not_drain(tmp_path: Path) -> None:
    """Exclusive that is not top of the queue must not arm drain; others may pack with running work."""
    db = open_db(tmp_path / "q.db")
    _hist(db, "p", "runner", 600)
    _hist(db, "p", "normal", 300)
    _hist(db, "p", "excl", 300)
    _running(db, "p", "runner", started=NOW - timedelta(seconds=100), priority=10)
    _task(db, "p", "normal", priority=90)
    _task(db, "p", "excl", priority=20, exclusive=True)

    data = tf.forecast_timeline(db, hours=4, now=NOW, project="p")
    at0 = _overlap_at_t0(data["bars"])
    ids = {b["task_id"] for b in at0}
    assert "runner" in ids
    assert "normal" in ids
    assert "excl" not in ids


def test_same_prio_older_exclusive_drains_via_fairshare(tmp_path: Path) -> None:
    """Same priority: older exclusive wins fairshare age over a newer peer — drain must arm."""
    db = open_db(tmp_path / "q.db")
    _hist(db, "p", "runner", 600)
    _hist(db, "p", "excl", 300)
    _hist(db, "p", "peer", 300)
    _running(db, "p", "runner", started=NOW - timedelta(seconds=100), priority=10)
    # Peer enqueued later; without fairshare age, naive enqueued_at order would pick peer first.
    _task(
        db,
        "p",
        "excl",
        priority=90,
        exclusive=True,
        enqueued_at=(NOW - timedelta(hours=3)).isoformat(),
    )
    _task(
        db,
        "p",
        "peer",
        priority=90,
        enqueued_at=(NOW - timedelta(minutes=5)).isoformat(),
    )

    data = tf.forecast_timeline(db, hours=4, now=NOW, project="p")
    at0 = _overlap_at_t0(data["bars"])
    assert len(at0) == 1
    assert at0[0]["task_id"] == "runner"
    by_id = {b["task_id"]: b for b in data["bars"]}
    assert by_id["excl"]["start_sec"] >= by_id["runner"]["end_sec"] - 1e-6
    assert by_id["peer"]["start_sec"] >= by_id["excl"]["end_sec"] - 1e-6
