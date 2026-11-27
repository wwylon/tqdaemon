"""F-370: enable/pause must not clobber a task claimed during the YAML patch."""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from tqdaemon._db_tasks import enable_task, upsert_task
from tqdaemon.config import Project
from tqdaemon.db import get_task, open_db, parse_task_yaml
from tqdaemon.operator_features import pause_task


def _setup(tmp_path: Path, enabled: bool):
    db = open_db(tmp_path / "q.db")
    q = tmp_path / "q"
    q.mkdir()
    proj = Project(name="p", root=tmp_path, queue_dir=q)
    yml = q / "t.yaml"
    yml.write_text(
        yaml.dump({"task_id": "t", "command": sys.executable, "args": ["-c", "pass"], "enabled": enabled}),
        encoding="utf-8",
    )
    upsert_task(db, parse_task_yaml(yml, proj))
    db.commit()
    return db


def _claim_during_patch(monkeypatch, db):
    import tqdaemon.yaml_patch as yp

    real = yp.patch_task_yaml

    def patched(*a, **k):
        real(*a, **k)
        db.execute("UPDATE tasks SET status='running' WHERE task_id='t'")
        db.commit()

    monkeypatch.setattr(yp, "patch_task_yaml", patched)


def test_enable_does_not_requeue_a_task_claimed_meanwhile(tmp_path: Path, monkeypatch) -> None:
    db = _setup(tmp_path, enabled=False)
    assert get_task(db, "p", "t")["status"] == "disabled"
    _claim_during_patch(monkeypatch, db)
    ok, err = enable_task(db, "p", "t")
    assert not ok and err
    assert get_task(db, "p", "t")["status"] == "running"


def test_enable_refuses_completed(tmp_path: Path) -> None:
    db = _setup(tmp_path, enabled=False)
    db.execute("UPDATE tasks SET status='completed' WHERE task_id='t'")
    db.commit()
    ok, err = enable_task(db, "p", "t")
    assert not ok and "retry" in (err or "")
    assert get_task(db, "p", "t")["status"] == "completed"


def test_pause_keeps_running_status_when_claimed_meanwhile(tmp_path: Path, monkeypatch) -> None:
    db = _setup(tmp_path, enabled=True)
    _claim_during_patch(monkeypatch, db)
    ok, note = pause_task(db, "p", "t")
    row = get_task(db, "p", "t")
    assert ok and note
    assert row["status"] == "running" and int(row["enabled"]) == 0
