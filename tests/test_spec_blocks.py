"""A directory scan must not re-register removed tasks, or queue old non_idempotent files on its own."""

from __future__ import annotations

import os
import time
from pathlib import Path

from tqdaemon._db_runs import remove_task
from tqdaemon._db_tasks import get_task, upsert_task
from tqdaemon.config import Project
from tqdaemon.db import open_db, parse_task_yaml
from tqdaemon.spec_blocks import STALE_SPEC_SEC, list_blocks
from tqdaemon.submit import submit_yaml_to_queue
from tqdaemon.yaml_sync import _sync_project, clear_yaml_mtime_cache


def _setup(tmp_path: Path, body: str = "", age_sec: float = 0.0):
    root = tmp_path / "p"
    qdir = root / "experiments" / "operator_queue"
    qdir.mkdir(parents=True)
    proj = Project(name="p", root=root, queue_dir=qdir)
    path = qdir / "rel.yaml"
    path.write_text(f"task_id: rel\ncommand: python\nargs: ['-c', 'pass']\n{body}", encoding="utf-8")
    if age_sec:
        old = time.time() - age_sec
        os.utime(path, (old, old))
    clear_yaml_mtime_cache()
    return proj, open_db(tmp_path / "q.db"), path


def _rescan(db, proj) -> None:
    clear_yaml_mtime_cache()  # what a daemon restart does
    _sync_project(db, proj)


def test_removed_task_stays_removed_after_restart(tmp_path: Path) -> None:
    proj, db, _ = _setup(tmp_path)
    _rescan(db, proj)
    assert get_task(db, "p", "rel") is not None
    assert remove_task(db, "p", "rel") is None
    _rescan(db, proj)
    _rescan(db, proj)
    assert get_task(db, "p", "rel") is None
    assert list_blocks(db) == [("p", "rel", "removed")]


def test_editing_a_removed_yaml_registers_it_again(tmp_path: Path) -> None:
    proj, db, path = _setup(tmp_path)
    _rescan(db, proj)
    remove_task(db, "p", "rel")
    path.write_text(path.read_text(encoding="utf-8") + "priority: 5\n", encoding="utf-8")
    _rescan(db, proj)
    assert get_task(db, "p", "rel") is not None and list_blocks(db) == []


def test_explicit_add_lifts_the_block(tmp_path: Path) -> None:
    proj, db, path = _setup(tmp_path)
    _rescan(db, proj)
    remove_task(db, "p", "rel")
    upsert_task(db, parse_task_yaml(path, proj))
    assert get_task(db, "p", "rel") is not None and list_blocks(db) == []


def test_old_non_idempotent_file_is_not_queued_by_the_scan(tmp_path: Path) -> None:
    proj, db, path = _setup(tmp_path, age_sec=STALE_SPEC_SEC + 60)
    _rescan(db, proj)
    _rescan(db, proj)
    assert get_task(db, "p", "rel") is None
    assert list_blocks(db) == [("p", "rel", "stale")]
    upsert_task(db, parse_task_yaml(path, proj))
    assert get_task(db, "p", "rel")["status"] == "queued"


def test_old_idempotent_or_disabled_file_registers(tmp_path: Path) -> None:
    for i, body in enumerate(("execution_semantics: idempotent\n", "enabled: false\n")):
        proj, db, _ = _setup(tmp_path / str(i), body, age_sec=STALE_SPEC_SEC + 60)
        _rescan(db, proj)
        assert get_task(db, "p", "rel") is not None, body


def test_explicit_submit_lifts_the_block(tmp_path: Path) -> None:
    proj, db, path = _setup(tmp_path)
    _rescan(db, proj)
    remove_task(db, "p", "rel")
    submit_yaml_to_queue(db, proj, path.read_text(encoding="utf-8"), filename="rel.yaml")
    assert get_task(db, "p", "rel") is not None and list_blocks(db) == []
