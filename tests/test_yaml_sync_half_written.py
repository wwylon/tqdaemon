"""A YAML caught mid-save (empty, just modified) is re-read later, not rejected with a spec.invalid notice."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tqdaemon import yaml_sync
from tqdaemon.config import DEFAULT_QUEUE_DIR, load_projects
from tqdaemon.db import open_db
from tqdaemon.yaml_sync import _FAILED_YAML, _sync_project, clear_yaml_mtime_cache


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(yaml_sync, "WRITE_SETTLE_SEC", 2.0)  # conftest turns it off for other tests
    home = tmp_path / "home"
    root = tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    home.mkdir()
    (home / "projects.yaml").write_text(f"projects:\n  p:\n    root: {root.as_posix()}\n", encoding="utf-8")
    db = open_db(home / "queue.db")
    clear_yaml_mtime_cache()
    _FAILED_YAML.clear()
    yield home, db, q, load_projects(home)["p"]
    db.close()


def _invalid_notices(home: Path) -> int:
    return sum("spec.invalid" in p.read_text(encoding="utf-8", errors="replace") for p in home.rglob("*.jsonl"))


def test_fresh_empty_file_is_reread_not_rejected(env, capsys) -> None:
    home, db, q, proj = env
    f = q / "t.yaml"
    f.write_text("", encoding="utf-8")
    _sync_project(db, proj, home=home)
    assert "is being written" in capsys.readouterr().err
    assert str(f) not in _FAILED_YAML
    assert _invalid_notices(home) == 0
    f.write_text("task_id: t\ncommand: python\n", encoding="utf-8")
    _sync_project(db, proj, home=home)
    assert db.execute("SELECT status FROM tasks WHERE task_id='t'").fetchone()[0] == "queued"


def test_old_empty_file_is_still_rejected(env, capsys) -> None:
    home, db, q, proj = env
    f = q / "t.yaml"
    f.write_text("", encoding="utf-8")
    old = time.time() - 60
    os.utime(f, (old, old))
    _sync_project(db, proj, home=home)
    assert "is being written" not in capsys.readouterr().err
    assert str(f) in _FAILED_YAML
