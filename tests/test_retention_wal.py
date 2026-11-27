"""F-350: usage_snapshot is pruned, the WAL is bounded and checkpointed, doctor reports the DB size."""

from __future__ import annotations

import time
from pathlib import Path

from tqdaemon.db import open_db
from tqdaemon.usage_track import prune_usage_snapshot


def test_usage_snapshot_is_pruned_by_age(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    now = int(time.time())
    for days_ago in (1, 40, 400):
        db.execute(
            "INSERT INTO usage_snapshot (ts, project, operator, cpu_seconds, gpu_seconds) VALUES (?, 'p', 'o', 1, 0)",
            (now - days_ago * 86400,),
        )
    db.commit()
    assert prune_usage_snapshot(db, keep_days=90) == 1
    assert db.execute("SELECT COUNT(*) FROM usage_snapshot").fetchone()[0] == 2
    db.close()


def test_connections_carry_a_wal_size_limit(tmp_path: Path) -> None:
    from tqdaemon.db import open_write_conn

    open_db(tmp_path / "q.db").close()
    conn = open_write_conn(tmp_path / "q.db")
    try:
        assert conn.execute("PRAGMA journal_size_limit").fetchone()[0] == 64 * 1024 * 1024
    finally:
        conn.close()


def test_hourly_maintenance_checkpoints_and_prunes(tmp_path: Path) -> None:
    from tqdaemon import daemon

    db = open_db(tmp_path / "q.db")
    db.execute(
        "INSERT INTO usage_snapshot (ts, project, operator, cpu_seconds, gpu_seconds) VALUES (1, 'p', 'o', 1, 0)"
    )
    db.commit()
    daemon._run_hourly_maintenance(db, tmp_path)
    assert db.execute("SELECT COUNT(*) FROM usage_snapshot").fetchone()[0] == 0  # epoch second 1 is ancient
    db.close()


def test_doctor_reports_database_size(tmp_path: Path) -> None:
    from tqdaemon.doctor_checks import run_checks

    open_db(tmp_path / "queue.db").close()
    names = {c["name"] for c in run_checks(tmp_path)["checks"]}
    assert "db_size" in names
