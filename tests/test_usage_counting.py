"""CPU and GPU time per run and hour: counted once, per process, and written every ten minutes."""

from __future__ import annotations

import sqlite3
import sys
from types import SimpleNamespace

import pytest

from tests.helpers.rows import add_task
from tqdaemon import daemon, why
from tqdaemon import runner as runner_mod
from tqdaemon.db import open_db
from tqdaemon.platform_proc import spawn_with_guard, terminate_job
from tqdaemon.runner import ActiveRun


class Proc:
    def __init__(self, pid: int, born: float, cpu: float) -> None:
        self.pid, self.born, self.cpu = pid, born, cpu

    def create_time(self) -> float:
        return self.born

    def cpu_times(self):
        return SimpleNamespace(user=self.cpu, system=0.0)


def _run(monkeypatch) -> ActiveRun:
    monkeypatch.setattr(runner_mod, "_CPU_COUNT", 1000)  # the cap has its own test
    run = ActiveRun.__new__(ActiveRun)
    run.accumulated_cpu_seconds = run._flushed_cpu_seconds = 0.0
    run._cpu_seen, run._cpu_scan_at = {}, None
    return run


def _scan(run: ActiveRun, now: float, *procs: Proc) -> float:
    run._get_psutil_proc = lambda pid: next(p for p in procs if p.pid == pid)  # type: ignore[method-assign]
    run._accumulate_cpu_times(list(procs), now)
    return run.drain_cpu_seconds()


def test_a_process_missed_once_is_not_counted_again(monkeypatch) -> None:
    run = _run(monkeypatch)
    root, child = Proc(1, 0.0, 1.0), Proc(2, 0.0, 5000.0)
    assert _scan(run, 100.0, root, child) == 0.0
    assert _scan(run, 110.0, root) == 0.0
    child.cpu += 20.0
    assert _scan(run, 120.0, root, child) == 20.0  # was 5020


def test_new_children_count_from_their_start_and_exits_lose_nothing(monkeypatch) -> None:
    run = _run(monkeypatch)
    root = Proc(1, 0.0, 1.0)
    _scan(run, 100.0, root)
    assert _scan(run, 110.0, root, Proc(2, 104.0, 6.0)) == 6.0
    root.cpu += 3.0
    assert _scan(run, 120.0, root) == 3.0  # the child's exit must not hide the parent's work


def test_an_old_stranger_and_a_reused_pid_are_no_usage(monkeypatch) -> None:
    run = _run(monkeypatch)
    root = Proc(1, 90.0, 1.0)
    _scan(run, 100.0, root, Proc(2, 95.0, 4.0))
    assert _scan(run, 110.0, root, Proc(3, 10.0, 9000.0)) == 0.0
    assert _scan(run, 120.0, root, Proc(2, 115.0, 2.0)) == 2.0


def test_never_more_than_the_computer_can_do(monkeypatch) -> None:
    run = _run(monkeypatch)
    monkeypatch.setattr(runner_mod, "_CPU_COUNT", 4)
    root = Proc(1, 0.0, 0.0)
    _scan(run, 100.0, root)
    root.cpu = 9999.0
    assert _scan(run, 109.0, root) == 40.0


def _active(run_id: int, cpu: float, util: float | None) -> SimpleNamespace:
    return SimpleNamespace(
        run_id=run_id,
        current_vram_gib=2.0 if util is not None else 0.0,
        current_gpu_util_pct=util,
        drain_cpu_seconds=lambda: cpu,
        task_row={"started_by": None},
    )


def test_usage_is_written_every_ten_minutes_into_one_row(tmp_path) -> None:
    conn = open_db(tmp_path / "queue.db")
    for rid in (1, 2):
        conn.execute(
            "INSERT INTO runs (run_id, project, task_id, started_at, status) VALUES (?, 'p', 't', 'x', 'running')",
            (rid,),
        )
    acc = daemon._UsageAccumulator()
    active = {("p", "a"): _active(1, 5.0, 80.0), ("p", "b"): _active(2, 1.0, 80.0)}
    for step, now in enumerate((1000.0, 1300.0, 1601.0)):
        acc.accumulate(active, 10.0)
        acc._last_mono = None  # each call stands for one 10 s interval
        acc.flush_if_due(conn, {}, now, wall=acc.op_since)
        rows = conn.execute("SELECT cpu_seconds, gpu_busy_seconds FROM usage_snapshot").fetchall()
        assert len(rows) == 1
        assert tuple(rows[0]) == pytest.approx([(6.0, 8.0), (6.0, 8.0), (18.0, 24.0)][step])
    runs = conn.execute("SELECT cpu_seconds, gpu_busy_seconds FROM runs ORDER BY run_id").fetchall()
    assert [tuple(r) for r in runs] == [pytest.approx((15.0, 12.0)), pytest.approx((3.0, 12.0))]
    conn.close()


def test_migration_fills_usage_from_the_samples(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("tqdaemon.migrations.os.cpu_count", lambda: 10)
    path = tmp_path / "queue.db"
    open_db(path).close()
    conn = sqlite3.connect(path)
    for stmt in (
        "ALTER TABLE runs DROP COLUMN cpu_seconds",
        "ALTER TABLE runs DROP COLUMN gpu_busy_seconds",
        "ALTER TABLE usage_snapshot DROP COLUMN gpu_busy_seconds",
        "ALTER TABLE usage_snapshot DROP COLUMN run_seconds",
        "ALTER TABLE usage_snapshot DROP COLUMN gpu_run_seconds",
        "DROP TABLE usage_forecast",
        "UPDATE config SET value = '49' WHERE key = 'schema_version'",
        "INSERT INTO runs (run_id, project, task_id, started_at, status) VALUES (1, 'p', 't', 'x', 'completed')",
        "INSERT INTO runs (run_id, project, task_id, started_at, finished_at, status, peak_vram_gib) VALUES "
        "(2, 'p', 'u', '1970-01-01T02:50:00Z', '1970-01-01T03:20:00Z', 'completed', 2)",
        "INSERT INTO usage_snapshot (ts, project, operator) VALUES (7200, 'p', NULL), (7200, 'p', 'me')",
        "INSERT INTO resource_history (run_id, ts, cpu_pct, gpu_util_pct) VALUES (1, 7200, 50, 100), (1, 7260, 50, 50), "
        "(1, 9000, 50, 50)",
    ):
        conn.execute(stmt)
    conn.commit()
    conn.close()
    conn = open_db(path)
    # 60 s and a gap cut to 120 s, at 5 of 10 cores
    assert tuple(conn.execute("SELECT cpu_seconds, gpu_busy_seconds FROM runs WHERE run_id = 1").fetchone()) == (
        900.0,
        120.0,
    )
    assert conn.execute("SELECT SUM(gpu_busy_seconds), COUNT(gpu_busy_seconds) FROM usage_snapshot").fetchone()[:] == (
        120.0,
        1,
    )
    kept = conn.execute("SELECT SUM(run_seconds), SUM(gpu_run_seconds) FROM usage_snapshot").fetchone()
    assert tuple(kept) == (600.0, 600.0)  # 10 of the 30 minutes were in that hour
    conn.close()


def test_why_shows_cores_not_percent(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("tqdaemon.why.os.cpu_count", lambda: 20)
    conn = open_db(tmp_path / "queue.db")
    conn.execute(
        "INSERT INTO runs (run_id, project, task_id, started_at, status, peak_cpu_pct) "
        "VALUES (1, 'p', 't', 'x', 'running', 25)"
    )
    add_task(conn, "p", "t", status="running", last_run_id=1)
    conn.commit()
    conn.close()
    conn = open_db(tmp_path / "queue.db")
    assert why.explain_task(conn, "p", "t")["measured_cpu_cores"] == 5.0
    conn.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_the_job_total_includes_processes_no_sample_saw(tmp_path) -> None:
    burn = "import time\nwhile time.process_time() < 0.3: pass"
    code = f"import subprocess, sys\nfor _ in range(2): subprocess.run([sys.executable, '-c', {burn!r}])"
    run = ActiveRun.__new__(ActiveRun)
    run.accumulated_cpu_seconds = run._flushed_cpu_seconds = 0.0
    run._cpu_seen, run._cpu_scan_at, run._job_cpu_base = {}, None, 0.0
    proc, run._guard_handle = spawn_with_guard([sys.executable, "-c", code])
    try:
        assert proc.wait(60) == 0
        run._accumulate_cpu_times([])  # every process is gone
        assert 0.6 <= run.drain_cpu_seconds() < 5.0
        run._accumulate_cpu_times([])
        assert run.drain_cpu_seconds() == 0.0
        run._job_cpu_base, run.accumulated_cpu_seconds = None, 0.0  # adopted: only what comes from now on
        run._accumulate_cpu_times([])
        assert run.accumulated_cpu_seconds == 0.0
    finally:
        terminate_job(run._guard_handle)


def test_the_last_seconds_of_an_ended_run_are_booked() -> None:
    acc, run = daemon._UsageAccumulator(), _active(7, 5.0, 0.0)
    acc.accumulate({("p", "a"): run}, 10.0)
    run.drain_cpu_seconds = lambda: 2.0
    acc.accumulate({}, 10.0)
    acc.accumulate({}, 10.0)
    assert acc.run_usage[7][0] == 7.0 and acc.op_usage[("p", None)]["run_seconds"] == 10.0
