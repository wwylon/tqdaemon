"""T-ram-avail: admission/hard-stop use working-set sum when below physical used."""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

from tests.test_daemon_tick_helpers import PressureRun
from tqdaemon import _win_procmem, daemon, pressure
from tqdaemon.resources import ResourceBudget, last_ram_holders, ram_used_gib, reset_ram_ws_cache


@pytest.fixture(autouse=True)
def _psutil_walk(monkeypatch, request):
    """These tests fake psutil; the Windows bulk snapshot would bypass the fakes."""
    if request.node.name != "test_real_bulk_snapshot_lists_this_process":
        monkeypatch.setattr("tqdaemon.resources._win_procmem.snapshot", lambda: None)


def _mem(*, rss: int, private: int | None = None, vms: int = 0):
    """Minimal psutil-like memory_info."""
    return SimpleNamespace(rss=rss, vms=vms or (private or 0), private=private)


def _proc(pid: int, name: str, mem):
    return SimpleNamespace(
        pid=pid,
        info={"pid": pid, "name": name, "memory_info": mem},
        name=lambda: name,
    )


def test_ram_used_prefers_working_set_when_below_physical(monkeypatch):
    """~80 GiB private / ~1 GiB WS must not report ~62 GiB used."""
    reset_ram_ws_cache()
    phys = SimpleNamespace(used=62 * 1024**3, total=64 * 1024**3, available=2 * 1024**3)
    monkeypatch.setattr("tqdaemon.resources.psutil.virtual_memory", lambda: phys)
    procs = [
        _proc(37732, "python", _mem(rss=1 * 1024**3, private=80 * 1024**3)),
        _proc(900, "chrome", _mem(rss=1 * 1024**3, private=2 * 1024**3)),
        _proc(1, "idle", _mem(rss=1 * 1024**3, private=1 * 1024**3)),
    ]
    monkeypatch.setattr(
        "tqdaemon.resources.psutil.process_iter",
        lambda attrs=None: iter(procs),
    )
    used = ram_used_gib()
    assert 2.9 <= used <= 3.1
    holders = last_ram_holders(3)
    assert holders[0]["pid"] == 37732
    assert holders[0]["private_gib"] == 80.0
    assert holders[0]["rss_gib"] == 1.0

    budget = ResourceBudget(
        {"cpu_total_cores": 8, "ram_total_gib": 64.0, "gpu_vram_total_gib": 0.0, "gpus": []},
        {"ram_limit_pct": 80, "ram_hard_limit_pct": 95, "cpu_limit_pct": 50, "gpu_limit_pct": 100},
    )
    # Seed uses ram_used_gib (~3); soft limit 51.2 — est 2 must fit.
    ok, reason = budget.fits(1.0, 0.0, 2.0)
    assert ok, reason


def test_incomplete_scan_keeps_physical_used(monkeypatch):
    reset_ram_ws_cache()
    phys = SimpleNamespace(used=62 * 1024**3, total=64 * 1024**3, available=2 * 1024**3)
    monkeypatch.setattr("tqdaemon.resources.psutil.virtual_memory", lambda: phys)

    clock = {"t": 0.0}

    def mono():
        return clock["t"]

    monkeypatch.setattr("tqdaemon.resources.time.monotonic", mono)

    def slow_iter(attrs=None):
        yield _proc(1, "a", _mem(rss=1024**3, private=1024**3))
        clock["t"] = 100.0  # past _WS_SCAN_BUDGET_SEC deadline
        yield _proc(2, "b", _mem(rss=1024**3, private=1024**3))

    monkeypatch.setattr("tqdaemon.resources.psutil.process_iter", slow_iter)
    assert abs(ram_used_gib() - 62.0) < 0.1
    assert last_ram_holders() == []


def test_hard_stop_block_reason_names_holders(monkeypatch):
    reset_ram_ws_cache()
    # Complete sample with working-set sum above hard limit (95% of 100 = 95).
    phys = SimpleNamespace(used=98 * 1024**3, total=100 * 1024**3, available=2 * 1024**3)
    monkeypatch.setattr("tqdaemon.resources.psutil.virtual_memory", lambda: phys)
    procs = [
        _proc(37732, "python", _mem(rss=50 * 1024**3, private=80 * 1024**3)),
        _proc(900, "chrome", _mem(rss=40 * 1024**3, private=45 * 1024**3)),
        _proc(12, "other", _mem(rss=10 * 1024**3, private=10 * 1024**3)),
    ]
    monkeypatch.setattr(
        "tqdaemon.resources.psutil.process_iter",
        lambda attrs=None: iter(procs),
    )
    # Use real ram_used_gib (do not monkeypatch it) so the sample is stored.
    seen = []
    monkeypatch.setattr(
        pressure,
        "set_task_error",
        lambda conn, p, t, code, block_reason=None: seen.append((code, block_reason)),
    )
    monkeypatch.setattr(
        pressure,
        "pick_victim",
        lambda conn, items, needed_gib, resource: (items[0][0], [(items[0][0], 1.5)]),
    )
    cfg = {"ram_hard_limit_pct": 95, "ram_limit_pct": 80, "stop_max_per_tick": 1}
    info = {"ram_total_gib": 100.0}
    run = PressureRun(ram=30.0)
    daemon._enforce_hard_pressure(object(), cfg, info, {("p", "r"): run}, 0.0)
    assert run.stopped and run.stop_reason == "ram_hard"
    assert seen[0][0] == "tq.stop.ram"
    reason = seen[0][1]
    assert "python:37732 ws=50.0 priv=80.0" in reason
    assert "chrome:900 ws=40.0 priv=45.0" in reason


def test_bulk_snapshot_drives_the_walk(monkeypatch):
    reset_ram_ws_cache()
    gib = 1024**3
    phys = SimpleNamespace(used=50 * gib, total=64 * gib, percent=78.0)
    monkeypatch.setattr("tqdaemon.resources.psutil.virtual_memory", lambda: phys)
    monkeypatch.setattr(
        "tqdaemon.resources._win_procmem.snapshot",
        lambda: [(0, "", 0, 0), (10, "big.exe", 20 * gib, 22 * gib), (11, "small.exe", 1 << 20, 1 << 20)],
    )
    monkeypatch.setattr("tqdaemon.resources.psutil.process_iter", lambda *a, **k: pytest.fail("psutil walk used"))
    assert abs(ram_used_gib() - 20.0) < 0.01
    assert last_ram_holders() == [{"pid": 10, "name": "big.exe", "rss_gib": 20.0, "private_gib": 22.0}]


@pytest.mark.skipif(not (os.name == "nt" and sys.maxsize > 2**32), reason="64-bit Windows only")
def test_real_bulk_snapshot_lists_this_process():
    snap = _win_procmem.snapshot()
    assert snap is not None
    mine = [row for row in snap if row[0] == os.getpid()]
    assert mine and mine[0][1].lower().startswith("python") and mine[0][2] > 0 and mine[0][3] > 0
