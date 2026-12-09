"""A run Windows ended from outside tq is re-queued when it is safe to run again."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from tests.helpers.rows import add_task
from tqdaemon import errors as tqerr
from tqdaemon.db import open_db
from tqdaemon.lifecycle import requeue_killed_outside

# The real incident (run 16989): failed 13:36:57Z, next daemon start 13:48:58Z, host not rebooted.
FINISHED = "2026-12-07T13:36:57.565168+00:00"
NEXT_START = datetime.fromisoformat("2026-12-07T13:48:58+00:00").timestamp()
KILLED = 1073807364


@pytest.mark.parametrize(
    ("idempotent", "exit_code", "age_extra", "earlier", "requeued"),
    [
        (1, KILLED, 0, 0, True),
        (1, KILLED, 0, 2, True),
        (1, KILLED, 0, 3, False),
        (0, KILLED, 0, 0, False),
        (1, 1, 0, 0, False),  # a real script failure
        (1, KILLED, 2 * 86400, 0, False),
    ],
)
def test_requeue_after_outside_kill(tmp_path: Path, idempotent, exit_code, age_extra, earlier, requeued) -> None:
    db = open_db(tmp_path / "q.db")
    add_task(db, task_id="t", status="failed")
    project = db.execute("SELECT project FROM tasks").fetchone()[0]
    db.execute("UPDATE tasks SET idempotent = ?, enabled = 1", (idempotent,))
    for code in [tqerr.RUN_KILLED_OUTSIDE] * earlier + [tqerr.RUN_NONZERO]:
        db.execute(
            "INSERT INTO runs (project, task_id, status, started_at, finished_at, exit_code, last_error_code) "
            "VALUES (?, 't', 'failed', ?, ?, ?, ?)",
            (project, FINISHED, FINISHED, exit_code, code),
        )
    db.commit()
    now = NEXT_START + age_extra
    assert bool(requeue_killed_outside(db, now=now)) is requeued
    assert db.execute("SELECT status FROM tasks").fetchone()[0] == ("queued" if requeued else "failed")
    assert requeue_killed_outside(db, now=now) == []  # a second daemon start changes nothing
    db.close()
