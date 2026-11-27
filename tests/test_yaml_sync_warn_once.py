"""A YAML that fails to parse warns once, then stays quiet until the file changes."""

from __future__ import annotations

import os
from pathlib import Path

from tqdaemon.config import DEFAULT_QUEUE_DIR, load_projects
from tqdaemon.db import open_db
from tqdaemon.yaml_sync import _FAILED_YAML, _sync_project


def test_failing_yaml_warns_once_until_changed(tmp_path: Path, capsys) -> None:
    home = tmp_path / "home"
    root = tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    home.mkdir()
    (home / "projects.yaml").write_text(f"projects:\n  p:\n    root: {root.as_posix()}\n", encoding="utf-8")
    bad = q / "bad.yaml"
    bad.write_text("name: nope\ncommand: python\n", encoding="utf-8")
    db = open_db(home / "queue.db")
    proj = load_projects(home)["p"]
    _FAILED_YAML.clear()

    _sync_project(db, proj, home=home)
    first = capsys.readouterr().err
    _sync_project(db, proj, home=home)
    second = capsys.readouterr().err
    assert "failed to parse bad.yaml" in first
    assert "failed to parse" not in second
    assert db.execute("SELECT COUNT(*) FROM tasks WHERE project='p'").fetchone()[0] == 1  # sentinel kept

    bad.write_text("name: still\ncommand: python\n", encoding="utf-8")
    os.utime(bad, (bad.stat().st_atime, bad.stat().st_mtime + 5))
    _sync_project(db, proj, home=home)
    assert "failed to parse bad.yaml" in capsys.readouterr().err
    db.close()
