"""C-033: content-addressed skip for tasks with cache: content."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.master_worker import seed_queued_task
from tqdaemon.content_cache import (
    compute_content_fingerprint,
    try_content_cache_skip,
)
from tqdaemon.db import open_db
from tqdaemon.errors import RUN_CACHE_HIT


def test_fingerprint_changes_with_input_file(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    inp = root / "data.txt"
    inp.write_text("a", encoding="utf-8")
    db = open_db(tmp_path / "q.db")
    seed_queued_task(
        db,
        project="demo",
        task_id="t1",
        resources={"cpu_cores": 1, "ram_gib": 1},
        requires='{"os":"any"}',
    )
    db.execute(
        "UPDATE tasks SET requires_paths = ?, idempotent = 1, command = 'true', args = '[]' "
        "WHERE project = 'demo' AND task_id = 't1'",
        ('["data.txt"]',),
    )
    db.commit()
    row = db.execute("SELECT * FROM tasks WHERE task_id = 't1'").fetchone()
    fp1 = compute_content_fingerprint(root, row)
    inp.write_text("b", encoding="utf-8")
    fp2 = compute_content_fingerprint(root, row)
    assert fp1 != fp2


def test_cache_skip_marks_completed(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    inp = root / "in.txt"
    inp.write_text("same", encoding="utf-8")
    db = open_db(tmp_path / "q.db")
    seed_queued_task(db, project="demo", task_id="t1")
    db.execute(  # cache: content opts in; idempotent alone no longer skips
        "UPDATE tasks SET requires_paths = ?, idempotent = 1, content_cache = 1, command = 'true', args = '[]' "
        "WHERE project = 'demo' AND task_id = 't1'",
        ('["in.txt"]',),
    )
    db.commit()
    row = db.execute("SELECT * FROM tasks WHERE task_id = 't1'").fetchone()
    fp = compute_content_fingerprint(root, row)
    db.execute(
        "INSERT INTO runs (project, task_id, status, started_at, finished_at, exit_code, content_fingerprint) "
        "VALUES ('demo', 't1', 'completed', '2026-01-01T00:00:00+00:00', '2026-01-01T00:01:00+00:00', 0, ?)",
        (fp,),
    )
    db.commit()
    result = try_content_cache_skip(db, "demo", "t1", root=root)
    assert result is not None and result["skipped"] is True
    assert result["error_code"] == RUN_CACHE_HIT
    assert db.execute("SELECT status FROM tasks WHERE task_id = 't1'").fetchone()["status"] == "completed"


def test_non_idempotent_never_skips(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    db = open_db(tmp_path / "q.db")
    seed_queued_task(db, project="demo", task_id="t1")
    assert try_content_cache_skip(db, "demo", "t1", root=root) is None
