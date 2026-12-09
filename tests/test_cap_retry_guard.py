"""auto_retry_on_cap must not loop on a task that gets no further."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.helpers.rows import add_task
from tqdaemon import errors as tqerr
from tqdaemon._db_tasks import apply_cap_auto_retry
from tqdaemon.db import open_db
from tqdaemon.log_issues import merge_metrics_payload


@pytest.mark.parametrize(
    ("pcts", "checkpoint", "outcome"),
    [
        ((40.0, 40.0), False, "no_progress"),
        ((40.0, 12.0), False, "no_progress"),
        ((40.0, 55.0), False, "queued"),
        ((40.0, 40.0), True, "queued"),
        ((None, None), False, "queued"),
        ((40.0,), False, "queued"),
    ],
)
def test_second_cap_without_progress_is_not_requeued(tmp_path: Path, pcts, checkpoint, outcome) -> None:
    db = open_db(tmp_path / "q.db")
    add_task(db, task_id="t", status="interrupted")
    project = db.execute("SELECT project FROM tasks").fetchone()[0]
    db.execute("UPDATE tasks SET auto_retry_on_cap = 1, execution_semantics = 'checkpointable'")
    metrics = '{"_checkpoint_at": 1.0}' if checkpoint else None
    for pct in pcts:
        db.execute(
            "INSERT INTO runs (project, task_id, status, started_at, progress_pct, last_error_code, metrics_json) "
            "VALUES (?, 't', 'interrupted', '2026-01-01T00:00:00+00:00', ?, ?, ?)",
            (project, pct, tqerr.RUN_CAP, metrics),
        )
    db.commit()
    assert apply_cap_auto_retry(db, project, "t") == outcome
    db.close()


def test_a_task_cannot_fake_a_checkpoint_through_metrics() -> None:
    assert "_checkpoint_at" not in merge_metrics_payload({"_checkpoint_at": 5}, {})
    assert merge_metrics_payload({}, {}, checkpoint_at=7.0)["_checkpoint_at"] == 7.0
