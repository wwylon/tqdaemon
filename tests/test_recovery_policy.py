"""docs/task_standards.md `execution_semantics`: what tq does by itself after a local run was lost or stopped early."""

from __future__ import annotations

import os
import time
from pathlib import Path

import psutil
import pytest

from tests.helpers.rows import add_run, add_task
from tqdaemon import daemon
from tqdaemon import errors as tqerr
from tqdaemon.db import get_task, open_db
from tqdaemon.lifecycle import requeue_orphaned_running
from tqdaemon.reap import kill_process_tree
from tqdaemon.runner import ActiveRun

KEY = ("p", "t")
RESTARTED = ["idempotent", "checkpointable", "non_idempotent", ""]


def _db(tmp_path: Path, semantics: str):
    db = open_db(tmp_path / "queue.db")
    add_task(db, *KEY, status="running", execution_semantics=semantics)
    return db, add_run(db, *KEY, status="running")


@pytest.mark.parametrize("reason", ["orphan", "clock-jump"])
@pytest.mark.parametrize("semantics,status", [(s, "queued") for s in RESTARTED] + [("at_most_once", "interrupted")])
def test_lost_local_run(tmp_path: Path, semantics: str, status: str, reason: str) -> None:
    db, _ = _db(tmp_path, semantics)
    requeue_orphaned_running(db, reason=reason, graceful_sec=0)
    assert get_task(db, *KEY)["status"] == status


def test_reused_pid_means_the_run_is_gone(tmp_path: Path) -> None:
    """After a reboot the recorded PID can belong to an unrelated process: re-queue, and leave that process alone."""
    db, run_id = _db(tmp_path, "")
    db.execute("UPDATE runs SET pid = ?, pid_create_time = 1000.0 WHERE run_id = ?", (os.getpid(), run_id))
    db.commit()
    requeue_orphaned_running(db, graceful_sec=0)
    task = get_task(db, *KEY)
    assert task["status"] == "queued" and task["last_error_code"] != tqerr.INFRA_ORPHAN_ALIVE


def test_one_create_time_tolerance_for_kill_and_adopt() -> None:
    from tqdaemon.adopt import live_wrapper
    from tqdaemon.reap import same_start

    me = psutil.Process()
    assert same_start(me.create_time() + 0.5, me.create_time())
    assert live_wrapper(me.pid, me.create_time() + 5) is False
    assert kill_process_tree(me.pid, create_time=me.create_time() + 5) == "skipped_reuse"


@pytest.mark.parametrize(
    "semantics,reason,status",
    [
        ("at_most_once", "ram_hard", "interrupted"),
        ("at_most_once", "over_limit", "interrupted"),
        ("at_most_once", "frozen_restart", "interrupted"),
        ("", "ram_hard", "stopped"),
        ("", "frozen_restart", "queued"),
    ],
)
def test_early_stop_by_tq(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, semantics: str, reason: str, status: str
) -> None:
    monkeypatch.setattr("tqdaemon.notify.emit_task_notify", lambda *a, **k: None)
    db, run_id = _db(tmp_path, semantics)
    run = ActiveRun(
        conn=db, task_row=get_task(db, *KEY), log_dir=tmp_path, cwd=tmp_path, graceful_stop_sec=1,
        db_path=tmp_path / "queue.db",
    )  # fmt: skip
    run.run_id, run.started_at, run._exit_code, run.stop_reason = run_id, time.monotonic(), -1, reason
    run._done.set()
    daemon._collect_finished_runs(db, {KEY: run}, tmp_path)
    assert get_task(db, *KEY)["status"] == status


@pytest.mark.parametrize("semantics,requeued", [("at_most_once", False), ("non_idempotent", True)])
def test_shutdown_requeue(tmp_path: Path, semantics: str, requeued: bool) -> None:
    db, _ = _db(tmp_path, semantics)
    assert (daemon._keys_to_requeue(db, {KEY: object()}) == [KEY]) is requeued
