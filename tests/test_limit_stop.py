"""A lowered running-task limit stops the newest run with ``over_limit``: it lands ``stopped`` and restarts later."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.rows import add_run, add_task
from tqdaemon import errors as tqerr
from tqdaemon import scheduler
from tqdaemon.daemon import decide_terminal_status
from tqdaemon.db import open_db
from tqdaemon.models import STATUS_STOPPED


def test_excess_stop_records_over_limit_and_lands_stopped(tmp_path: Path) -> None:
    db = open_db(tmp_path / "queue.db")
    add_task(db, task_id="t", status="running")
    run_id = add_run(db, task_id="t", status="running")
    rows = db.execute("SELECT project, task_id, stop_requested FROM tasks").fetchall()
    assert scheduler._stop_excess(db, tmp_path, rows, 1, lambda p, t, left: "x", "excess-stop") == 1
    reason = db.execute("SELECT stop_reason FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0]
    assert reason == "over_limit"
    assert db.execute("SELECT stop_requested FROM tasks").fetchone()[0] == 1
    for code in (0, 75, -1):
        status, err, by = decide_terminal_status(
            code, reason, reader_crashed=False, stop_requested=True, negative_exit=False
        )
        assert (status, err, by) == (STATUS_STOPPED, tqerr.STOP_LIMIT, "tq")
    db.close()


class _FakeRun:
    def __init__(self) -> None:
        self.stop_reason = None
        self.stopped = False

    def request_cooperative_suspend(self, home) -> None:
        pass

    def suspend_grace_elapsed(self, grace) -> bool:
        return True

    def stop(self, *, background=False) -> None:
        self.stopped = True

    def elapsed_sec(self) -> float:
        return 1.0


def test_daemon_adopts_over_limit_and_reaps_as_stopped(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from tqdaemon.daemon import _collect_finished_runs, _enforce_stops_and_caps

    db = open_db(tmp_path / "queue.db")
    add_task(db, task_id="t", status="running")
    add_run(db, task_id="t", status="running")
    rows = db.execute("SELECT project, task_id, stop_requested FROM tasks").fetchall()
    scheduler._stop_excess(db, tmp_path, rows, 1, lambda p, t, left: "x", "excess-stop")
    run = _FakeRun()
    _enforce_stops_and_caps(db, {("p", "t"): run}, tmp_path, 0.0)
    assert run.stop_reason == "over_limit" and run.stopped
    done: dict = {}
    finished = SimpleNamespace(
        _exit_code=-1,
        stop_reason=run.stop_reason,
        run_id=None,
        reader_crashed=False,
        poll=lambda: True,
        elapsed_sec=lambda: 1.0,
        finalize=lambda status, **kw: done.update(status=status, **kw),
    )
    _collect_finished_runs(db, {("p", "t"): finished}, tmp_path)
    assert done["status"] == STATUS_STOPPED and done["last_error_code"] == tqerr.STOP_LIMIT
    db.close()


def test_stopped_task_restarts_only_when_the_cap_allows(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from tqdaemon.config import Project

    db = open_db(tmp_path / "queue.db")
    add_task(db, task_id="busy", status="running")
    add_run(db, task_id="busy", status="running")
    add_task(db, task_id="victim", status="stopped", ram=1)
    started: list = []
    monkeypatch.setattr(
        scheduler,
        "_start_local_run",
        lambda c, h, p, row, key, r, g: started.append(key) or SimpleNamespace(run_id=None),
    )
    monkeypatch.setattr("tqdaemon.resources.ram_used_gib", lambda **_k: 0.0)
    monkeypatch.setattr(scheduler, "ram_used_gib", lambda **_k: 0.0)
    system = {"cpu_total_cores": 16, "ram_total_gib": 64.0, "gpu_vram_total_gib": 0.0, "gpus": []}
    projects = {"p": Project(name="p", root=tmp_path, queue_dir=tmp_path / "q")}
    for cap, expected in ((1, []), (2, [("p", "victim")])):
        cfg = {"max_running_tasks": cap, "admit_max_per_tick": 1, "cpu_limit_pct": 100, "ram_limit_pct": 90}
        scheduler._local_admit_queued(db, tmp_path, projects, {}, system, cfg, 30, False)
        assert started == expected, cap
    db.close()
