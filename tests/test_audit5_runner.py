"""Audit round 5: runner start failures (F-368, F-369)."""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from tqdaemon._db_tasks import upsert_task
from tqdaemon.config import Project
from tqdaemon.db import get_task, open_db, parse_task_yaml
from tqdaemon.runner import ActiveRun


def _db_with_task(tmp_path: Path):
    db = open_db(tmp_path / "q.db")
    proj = Project(name="p", root=tmp_path, queue_dir=tmp_path / "q")
    yml = tmp_path / "t.yaml"
    yml.write_text(yaml.dump({"task_id": "t", "command": sys.executable, "args": ["-c", "pass"]}), encoding="utf-8")
    upsert_task(db, parse_task_yaml(yml, proj))
    db.commit()
    return db


def test_f368_log_dir_error_returns_error_instead_of_raising(tmp_path: Path) -> None:
    db = _db_with_task(tmp_path)
    blocker = tmp_path / "logs_is_a_file"
    blocker.write_text("x", encoding="utf-8")
    run = ActiveRun(conn=db, task_row=get_task(db, "p", "t"), log_dir=blocker / "p", cwd=tmp_path)
    err = run.start(use_resume=False)
    assert err and "start preparation failed" in err
    assert get_task(db, "p", "t")["status"] == "queued"  # untouched; caller does the guarded transition


def test_f369_claim_exception_does_not_fail_the_task(tmp_path: Path, monkeypatch) -> None:
    import sqlite3

    import tqdaemon.db as tqdb

    db = _db_with_task(tmp_path)

    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(tqdb, "claim_and_insert_local_run", boom)
    run = ActiveRun(conn=db, task_row=get_task(db, "p", "t"), log_dir=tmp_path / "logs", cwd=tmp_path)
    err = run.start(use_resume=False)
    assert err and err.startswith("claim failed")
    assert get_task(db, "p", "t")["status"] == "queued"
