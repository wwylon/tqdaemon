"""A YAML deleted between listing and reading is treated as removed, not as an invalid spec."""

from __future__ import annotations

from pathlib import Path

from tqdaemon import yaml_sync
from tqdaemon.config import Project
from tqdaemon.db import open_db


def test_file_deleted_during_sync_is_not_reported_invalid(tmp_path: Path, monkeypatch) -> None:
    qdir = tmp_path / "p" / "queue"
    qdir.mkdir(parents=True)
    proj = Project(name="p", root=tmp_path / "p", queue_dir=qdir)
    path = qdir / "gone.yaml"
    path.write_text("task_id: gone\ncommand: echo\nargs: []\n", encoding="utf-8")
    db = open_db(tmp_path / "q.db")
    yaml_sync.clear_yaml_mtime_cache()

    def _vanish(*args, **kwargs):
        path.unlink()
        raise FileNotFoundError(2, "No such file or directory", str(path))

    monkeypatch.setattr(yaml_sync, "parse_task_yaml_many", _vanish)
    invalid = []
    monkeypatch.setattr(yaml_sync, "_note_invalid_file", lambda s, p, exc: invalid.append(p))
    yaml_sync._sync_project(db, proj)
    assert invalid == []
    assert str(path) not in yaml_sync._FAILED_YAML
    assert db.execute("SELECT 1 FROM tasks WHERE task_id = 'gone'").fetchone() is None
    db.close()
