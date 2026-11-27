"""F-373/F-374: relocate is atomic and re-checks running tasks under the write lock."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.helpers.master_worker import seed_queued_task
from tests.test_project_relocate import _make_tree, _write_registry
from tqdaemon import project_relocate
from tqdaemon.config import DEFAULT_QUEUE_DIR
from tqdaemon.db import open_db


def _setup(tmp_path: Path):
    home, old, new = tmp_path / "home", tmp_path / "old", tmp_path / "new"
    _make_tree(old)
    _make_tree(new)
    _write_registry(home, "p", old)
    db = open_db(home / "queue.db")
    seed_queued_task(db, project="p", task_id="a", dispatch="local")
    src = str(old / DEFAULT_QUEUE_DIR / "a.yaml")
    db.execute("UPDATE tasks SET yaml_source = ? WHERE task_id='a'", (src,))
    db.commit()
    return home, new, db, src


def test_f373_failed_reload_rolls_back_yaml_source(tmp_path: Path, monkeypatch) -> None:
    home, new, db, src = _setup(tmp_path)
    registry_before = (home / "projects.yaml").read_text(encoding="utf-8")
    real = project_relocate.load_projects
    calls = {"n": 0}

    def flaky(h):
        calls["n"] += 1
        if calls["n"] >= 2:  # first call: load_project_or_raise; second: the post-rewrite reload
            raise RuntimeError("bad projects.yaml")
        return real(h)

    monkeypatch.setattr(project_relocate, "load_projects", flaky)
    with pytest.raises(RuntimeError):
        project_relocate.relocate_project_files(home, db, "p", new)
    assert db.execute("SELECT yaml_source FROM tasks WHERE task_id='a'").fetchone()[0] == src
    assert (home / "projects.yaml").read_text(encoding="utf-8") == registry_before
    db.close()


def test_f374_running_task_refused_under_lock(tmp_path: Path) -> None:
    home, new, db, src = _setup(tmp_path)
    db.execute("UPDATE tasks SET status='running' WHERE task_id='a'")
    db.commit()
    with pytest.raises(ValueError, match="running"):
        project_relocate.relocate_project_files(home, db, "p", new)
    assert not db.in_transaction
    assert db.execute("SELECT yaml_source FROM tasks WHERE task_id='a'").fetchone()[0] == src
    db.close()
