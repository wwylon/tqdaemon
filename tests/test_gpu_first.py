"""GPU-first ordering: GPU tasks go before CPU tasks while the GPU is idle."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.helpers.rows import add_task
from tqdaemon import scheduler
from tqdaemon.config import Project
from tqdaemon.db import open_db
from tqdaemon.resources import gpu_first_active, sort_queued_fairshare


def _row(tid, priority=50, gpu=0.0, enq="2026-01-01T00:00:00+00:00"):
    return {
        "project": "p",
        "task_id": tid,
        "priority": priority,
        "enqueued_at": enq,
        "resources": '{"gpu_vram_gib": %s}' % gpu,
    }


def test_gpu_task_first_only_when_enabled():
    rows = [_row("cpu", enq="2026-01-01T00:00:00+00:00"), _row("gpu", gpu=4, enq="2026-01-01T00:00:01+00:00")]
    assert [r["task_id"] for r in sort_queued_fairshare(rows, {})] == ["cpu", "gpu"]
    assert [r["task_id"] for r in sort_queued_fairshare(rows, {}, gpu_first=True)] == ["gpu", "cpu"]


def test_gpu_first_beats_priority_and_keeps_priority_within_groups():
    rows = [
        _row("cpu-high", priority=90),
        _row("gpu-low", priority=10, gpu=4),
        _row("cpu-low", priority=20),
        _row("gpu-high", priority=40, gpu=4),
    ]
    on = [r["task_id"] for r in sort_queued_fairshare(rows, {}, gpu_first=True)]
    assert on == ["gpu-high", "gpu-low", "cpu-high", "cpu-low"]
    off = [r["task_id"] for r in sort_queued_fairshare(rows, {})]
    assert off == ["cpu-high", "gpu-high", "cpu-low", "gpu-low"]


def test_gpu_first_active_only_while_gpu_idle():
    assert gpu_first_active({"gpu_first": 1}, {"gpu_running_by_proj": {}}) is True
    assert gpu_first_active({"gpu_first": 1}, {"gpu_running_by_proj": {"p": 1}}) is False
    assert gpu_first_active({"gpu_first": 0}, {"gpu_running_by_proj": {}}) is False


def test_config_key_is_valid():
    from tqdaemon.config import validate_config

    assert validate_config("gpu_first", "0") is None
    assert validate_config("gpu_first", "2") is not None


def test_admission_gives_the_slot_to_a_runnable_gpu_task(tmp_path, monkeypatch):
    """One slot: a low-priority GPU task beats high-priority CPU work; a dep-blocked one does not."""
    system = {
        "cpu_total_cores": 16,
        "ram_total_gib": 64.0,
        "gpu_vram_total_gib": 24.0,
        "gpus": [{"index": 0, "vram_gib_total": 24.0, "vram_gib_free": 24.0, "vram_used_gib": 0.0}],
    }
    monkeypatch.setattr("tqdaemon.resources.ram_used_gib", lambda **_k: 0.0)
    monkeypatch.setattr(scheduler, "ram_used_gib", lambda **_k: 0.0)
    for name, deps, expected in (("free", "[]", "gpu"), ("blocked", '["p/missing"]', "cpu")):
        conn = open_db(tmp_path / f"{name}.db")
        for tid, prio, gpu, dep in (("cpu", 90, 0, "[]"), ("gpu", 10, 4, deps)):
            add_task(conn, task_id=tid, cpu=1, ram=1, vram=gpu, priority=prio, depends_on=dep)
        started: list = []
        monkeypatch.setattr(
            scheduler,
            "_start_local_run",
            lambda c, h, p, row, key, r, g, started=started: started.append(key) or SimpleNamespace(run_id=None),
        )
        projects = {"p": Project(name="p", root=tmp_path, queue_dir=tmp_path / "q")}
        cfg = {"max_running_tasks": 1, "admit_max_per_tick": 1, "cpu_limit_pct": 100, "ram_limit_pct": 90}
        scheduler._local_admit_queued(conn, tmp_path, projects, {}, system, cfg, 30, False)
        assert started == [("p", expected)], name
        conn.close()


@pytest.mark.parametrize("excl_prio, running, expected", [(90, True, []), (90, False, ["excl"]), (5, True, ["gpu"])])
def test_exclusive_task_is_not_passed_by_gpu_tasks(tmp_path, monkeypatch, excl_prio, running, expected):
    """A GPU task ended and a CPU task still runs: the GPU task may only start if it outranks the exclusive one."""
    system = {
        "cpu_total_cores": 16,
        "ram_total_gib": 64.0,
        "gpu_vram_total_gib": 24.0,
        "gpus": [{"index": 0, "vram_gib_total": 24.0, "vram_gib_free": 24.0, "vram_used_gib": 0.0}],
    }
    monkeypatch.setattr("tqdaemon.resources.ram_used_gib", lambda **_k: 0.0)
    monkeypatch.setattr(scheduler, "ram_used_gib", lambda **_k: 0.0)
    conn = open_db(tmp_path / "q.db")
    for tid, prio, gpu in (("busy", 50, 0), ("excl", excl_prio, 0), ("gpu", 45, 4)):
        add_task(conn, task_id=tid, cpu=1, ram=1, vram=gpu, priority=prio)
    conn.execute("UPDATE tasks SET exclusive = 1 WHERE task_id = 'excl'")
    conn.execute("UPDATE tasks SET status = ? WHERE task_id = 'busy'", ("running" if running else "completed",))
    conn.commit()
    started: list = []
    monkeypatch.setattr(
        scheduler,
        "_start_local_run",
        lambda c, h, p, row, key, r, g: started.append(key[1]) or SimpleNamespace(run_id=None),
    )
    projects = {"p": Project(name="p", root=tmp_path, queue_dir=tmp_path / "q")}
    cfg = {"admit_max_per_tick": 1, "cpu_limit_pct": 100, "ram_limit_pct": 90}
    scheduler._local_admit_queued(conn, tmp_path, projects, {}, system, cfg, 30, False)
    assert started == expected
    conn.close()
