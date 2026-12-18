"""C-032: failure signature classifier + transient auto-retry."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.master_worker import seed_queued_task
from tqdaemon.db import apply_transient_auto_retry, open_db
from tqdaemon.failure_signature import classify_failure_signature


def test_classify_cuda_oom_transient() -> None:
    sig = classify_failure_signature(
        error_code="tq.run.nonzero",
        exit_code=1,
        excerpt="torch.cuda.OutOfMemoryError: CUDA out of memory.",
    )
    assert sig["kind"] == "transient"
    assert sig["signature"] == "cuda_oom"
    assert sig["retry"] is True
    assert sig["bump"] == "vram"


def test_classify_syntax_deterministic() -> None:
    sig = classify_failure_signature(excerpt="SyntaxError: invalid syntax")
    assert sig["kind"] == "deterministic"
    assert sig["retry"] is False


def test_classify_exit_oom_kill() -> None:
    sig = classify_failure_signature(exit_code=137)
    assert sig["kind"] == "transient"
    assert sig["bump"] == "ram"


def test_transient_auto_retry_bumps_vram_and_requeues(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    seed_queued_task(
        db,
        project="demo",
        task_id="t1",
        resources={"cpu_cores": 1, "ram_gib": 2, "gpu_vram_gib": 8},
    )
    db.execute("UPDATE tasks SET status = 'failed', max_attempts = 3 WHERE project = 'demo'")
    db.execute(
        "INSERT INTO runs (project, task_id, status, started_at, finished_at, exit_code) "
        "VALUES ('demo', 't1', 'failed', '2026-01-01T00:00:00+00:00', '2026-01-01T00:01:00+00:00', 1)"
    )
    db.commit()
    sig = classify_failure_signature(excerpt="CUDA out of memory")
    outcome = apply_transient_auto_retry(db, "demo", "t1", signature=sig)
    assert outcome == "queued"
    row = db.execute("SELECT status, resources, block_reason FROM tasks WHERE task_id = 't1'").fetchone()
    assert row["status"] == "queued"
    assert "auto-retry" in (row["block_reason"] or "")
    res = json.loads(row["resources"])
    assert res["gpu_vram_gib"] == 10.0  # 8 * 1.25


def test_deterministic_does_not_auto_retry(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    seed_queued_task(db, project="demo", task_id="t1")
    db.execute("UPDATE tasks SET status = 'failed', max_attempts = 3 WHERE project = 'demo'")
    db.commit()
    sig = classify_failure_signature(excerpt="AssertionError: expected 1")
    assert apply_transient_auto_retry(db, "demo", "t1", signature=sig) == "deterministic"
    assert db.execute("SELECT status FROM tasks WHERE task_id = 't1'").fetchone()["status"] == "failed"
