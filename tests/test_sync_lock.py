"""A locked database ends the sync pass at once, deletes nothing, and is reported."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tqdaemon import doctor_checks, lock_diag, yaml_sync
from tqdaemon._cli_project import _print_added
from tqdaemon.config import Project
from tqdaemon.db import open_db


def test_lock_stops_the_pass_and_keeps_rows(tmp_path: Path, monkeypatch) -> None:
    queue = tmp_path / "p" / "q"
    queue.mkdir(parents=True)
    for name in ("a", "b", "c"):
        (queue / f"{name}.yaml").write_text(f"task_id: {name}\ncommand: python\n", encoding="utf-8")
    project = Project(name="p", root=tmp_path / "p", queue_dir=queue)
    db = open_db(tmp_path / "q.db")
    yaml_sync.clear_yaml_mtime_cache()
    yaml_sync._sync_project(db, project)
    real = yaml_sync._parse_and_upsert
    calls = []

    def locked(*_a, **_k):
        calls.append(1)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(yaml_sync, "_parse_and_upsert", locked)
    monkeypatch.setattr(lock_diag, "report_lock", lambda _f: None)
    stats = yaml_sync._sync_project(db, project, force=True, home=tmp_path)
    assert len(calls) == 1
    assert "p" in lock_diag.locked_projects(tmp_path)
    assert stats["db_error"] == "database is locked" and stats["deleted"] == 0
    assert db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 3
    monkeypatch.setattr(yaml_sync, "_parse_and_upsert", real)
    yaml_sync._sync_project(db, project, force=True, home=tmp_path)
    assert lock_diag.locked_projects(tmp_path) == {}
    db.close()


def test_lock_report_names_processes_once(tmp_path: Path, monkeypatch, capsys) -> None:
    lock_diag._LAST_REPORT.clear()
    monkeypatch.setattr(lock_diag, "queue_processes", lambda: ["42 python.exe: tq mcp"])
    thread = lock_diag.report_lock(tmp_path / "q.db")
    assert thread is not None
    thread.join(10)
    err = capsys.readouterr().err
    assert "42 python.exe: tq mcp" in err and "--- thread" in err
    assert lock_diag.report_lock(tmp_path / "q.db") is None


def test_add_with_no_task_ids_fails() -> None:
    with pytest.raises(SystemExit, match="no task was registered"):
        _print_added("p", [])


def test_a_locked_sync_is_reported_until_one_succeeds(tmp_path):
    lock_diag.set_locked(tmp_path, "p", "database is locked")
    first = lock_diag.locked_projects(tmp_path)
    assert "p (since " in lock_diag.describe_locked(first)
    lock_diag.set_locked(tmp_path, "p", "database is locked")
    assert lock_diag.locked_projects(tmp_path) == first
    checks = {c["name"]: c for c in doctor_checks.run_checks(tmp_path)["checks"]}
    assert checks["yaml_sync"]["level"] == "warn"
    lock_diag.set_locked(tmp_path, "p", None)
    assert lock_diag.locked_projects(tmp_path) == {} and not (tmp_path / lock_diag.STATE_FILE).exists()


def test_process_list_never_asks_for_open_files(monkeypatch) -> None:
    """``open_files`` can hang on Windows and froze the process that asked (2026-12-07)."""
    import psutil

    def forbidden(_self):
        raise AssertionError("open_files must not be called")

    monkeypatch.setattr(psutil.Process, "open_files", forbidden)
    assert isinstance(lock_diag.queue_processes(), list)


def test_a_broken_yaml_does_not_leave_the_write_lock_held(tmp_path: Path) -> None:
    queue = tmp_path / "p" / "q"
    queue.mkdir(parents=True)
    (queue / "bad.yaml").write_text("command: python\n", encoding="utf-8")  # no task_id
    (queue / "good.yaml").write_text("task_id: good\ncommand: python\n", encoding="utf-8")
    project = Project(name="p", root=tmp_path / "p", queue_dir=queue)
    db = open_db(tmp_path / "q.db")
    yaml_sync.clear_yaml_mtime_cache()
    yaml_sync._FAILED_YAML.clear()
    for _pass in range(3):  # the second pass takes the cached-failure and cache-hit paths
        yaml_sync._sync_project(db, project)
        assert not db.in_transaction
    other = sqlite3.connect(tmp_path / "q.db", timeout=0.2)
    other.execute("BEGIN IMMEDIATE")
    other.rollback()
    other.close()
    db.close()
