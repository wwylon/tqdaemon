"""2026-12-09: a cold-cache sync must not hold the write lock for the whole folder scan."""

from __future__ import annotations

from pathlib import Path

from tqdaemon import yaml_sync
from tqdaemon.config import DEFAULT_QUEUE_DIR, load_projects
from tqdaemon.db import open_db
from tqdaemon.yaml_sync import _sync_project, clear_yaml_mtime_cache


def _setup(tmp_path: Path, n: int):
    home, root = tmp_path / "home", tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    home.mkdir()
    (home / "projects.yaml").write_text(f"projects:\n  p:\n    root: {root.as_posix()}\n", encoding="utf-8")
    for i in range(n):
        (q / f"t{i:02d}.yaml").write_text(f"task_id: t{i:02d}\ncommand: python\n", encoding="utf-8")
    clear_yaml_mtime_cache()
    return home, open_db(home / "queue.db")


def test_scan_commits_in_slices(tmp_path: Path, monkeypatch) -> None:
    home, db = _setup(tmp_path, 6)
    monkeypatch.setattr(yaml_sync, "_SYNC_COMMIT_SLICE_SEC", -1.0)  # every file ends a slice
    seen: list[bool] = []
    orig = yaml_sync._sync_one_file

    def spy(s, path, st=None):
        seen.append(s.conn.in_transaction)  # open at the start of a file = held over from the previous one
        orig(s, path, st)

    monkeypatch.setattr(yaml_sync, "_sync_one_file", spy)
    stats = _sync_project(db, load_projects(home)["p"], home=home)
    assert stats["upserted"] == 6
    assert not any(seen), seen
    assert db.execute("SELECT COUNT(*) FROM tasks WHERE project = 'p'").fetchone()[0] == 6
    # committed files are cached: a second pass parses nothing
    misses = yaml_sync._yaml_cache_misses
    _sync_project(db, load_projects(home)["p"], home=home)
    assert yaml_sync._yaml_cache_misses == misses
    db.close()


def test_relocate_keeps_one_transaction(tmp_path: Path, monkeypatch) -> None:
    home, db = _setup(tmp_path, 4)
    monkeypatch.setattr(yaml_sync, "_SYNC_COMMIT_SLICE_SEC", -1.0)
    seen: list[bool] = []
    orig = yaml_sync._sync_one_file

    def spy(s, path, st=None):
        seen.append(s.conn.in_transaction)
        orig(s, path, st)

    monkeypatch.setattr(yaml_sync, "_sync_one_file", spy)
    _sync_project(db, load_projects(home)["p"], home=home, preserve_status=True)
    assert seen[0] is False and all(seen[1:]), seen
    db.close()
