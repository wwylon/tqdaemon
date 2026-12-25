"""Host signals (``tqdaemon.host_signals``): readings, the minute rows and the core types."""

from __future__ import annotations

import logging
import sys
from types import SimpleNamespace

import pytest

from tqdaemon import errors as tqerr
from tqdaemon import filters, resources
from tqdaemon import host_signals as hs
from tqdaemon.db import open_db


@pytest.fixture(autouse=True)
def _clean():
    hs._state.clear()
    yield
    hs._state.clear()


class FakeReader:
    def __init__(self, *readings):
        self.readings = list(readings)

    def read(self):
        value = self.readings.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def _feed(*readings, start=100.0):
    reader = FakeReader(*readings)
    assert hs.collect(start, lambda: reader) is None  # the first pass only opens the counters
    for i in range(1, len(readings) + 1):
        hs.collect(start + 10.0 * i)
    return start + 10.0 * len(readings)


def test_collect_keeps_the_interval_and_fills_missing_signals():
    now = _feed({"cpu_pct": 50.0})
    assert hs.collect(now + 5.0) is None  # too early: the fake has no reading left, so a read would switch it off
    last = hs.latest(now + 5.0)
    assert last["cpu_pct"] == 50.0 and last["temp_c"] is None and last["ram_pct"] > 0
    assert hs.latest(now + 61.0) is None  # stale


def test_a_failing_reader_is_switched_off_once(caplog):
    with caplog.at_level(logging.WARNING):
        now = _feed(OSError("no counters"))
        assert hs.collect(now + 100.0) is None and hs.collect(now + 200.0) is None
    assert len(caplog.records) == 1 and hs.latest(now) is None


def test_minute_row_averages_and_any_input_counts_as_present(tmp_path):
    conn = open_db(tmp_path / "q.db")
    readings = [{"cpu_pct": 80.0 + i, "user_idle_sec": 300.0 if i else 2.0, "locked": 0} for i in range(7)]
    now = _feed(*readings)
    assert hs.store_minute(conn, 2, lambda: 5.0, now - 30.0) is False  # not a minute yet
    assert hs.store_minute(conn, 2, lambda: 5.0, now) is True
    assert hs.store_minute(conn, 2, lambda: 5.0, now) is False
    row = dict(conn.execute("SELECT * FROM host_samples").fetchone())
    assert (row["cpu_pct"], row["user_idle_sec"], row["locked"]) == (83.0, 2.0, 0)
    assert (row["running_tasks"], row["declared_cores"], row["cpu_power_w"]) == (2, 5.0, None)
    conn.execute("UPDATE host_samples SET ts = ts - ?", (86400 * (hs.KEEP_DAYS + 1),))
    hs.prune(conn)
    assert conn.execute("SELECT COUNT(*) FROM host_samples").fetchone()[0] == 0
    conn.close()


def test_speed_is_relative_to_the_best_busy_speed(tmp_path):
    conn = open_db(tmp_path / "q.db")
    insert = "INSERT INTO host_samples (ts, cpu_pct, cpu_perf_pct) VALUES (?, ?, ?)"
    conn.executemany(insert, [(i, 95.0, 300.0) for i in range(20)] + [(i, 10.0, 400.0) for i in range(100)])
    hs.refresh_best(conn)
    now = _feed({"cpu_pct": 95.0, "cpu_perf_pct": 240.0})
    assert hs.latest(now)["speed_pct"] is None  # 20 busy minutes are too few; idle turbo speed does not count
    conn.executemany(insert, [(i, 95.0, 300.0) for i in range(20)])
    hs.refresh_best(conn)
    assert hs.latest(now)["speed_pct"] == pytest.approx(80.0)
    conn.close()


def _core(eff: int, mask: int) -> bytes:
    rec = bytearray(48)
    rec[4], rec[9] = 48, eff
    rec[32:40] = mask.to_bytes(8, "little")
    return bytes(rec)


def _cache(level: int, mask: int) -> bytes:
    rec = bytearray(56)
    rec[4], rec[8] = 56, level
    rec[40:48] = mask.to_bytes(8, "little")
    return bytes(rec)


def test_topology_tells_low_power_cores_by_the_missing_l3():
    cores = _core(1, 0b11) + _core(1, 0b1100) + _core(0, 1 << 4) + _core(0, 1 << 5) + _core(0, 1 << 6)
    topo = hs.parse_topology(cores, _cache(2, 0b1111111) + _cache(3, 0b0111111))
    assert topo == hs.Topology(performance=2, smt=2, efficient=2, low_power=1)
    assert topo.capacity() == pytest.approx(3.6) and "1 low-power" in topo.describe()


def test_topology_of_equal_cores():
    topo = hs.parse_topology(_core(0, 0b11) + _core(0, 0b1100), _cache(3, 0b1111))
    assert topo == hs.Topology(performance=2, smt=2, efficient=0, low_power=0) and not topo.hybrid


def test_this_machine_reads_without_error():
    reader = (hs.WindowsReader if sys.platform == "win32" else hs.PosixReader)()
    values = reader.read()
    assert set(values) <= set(hs.SIGNALS)
    if sys.platform == "win32":
        assert 0 < values["commit_pct"] <= 100 and values["locked"] in (0, 1, None)
    assert hs.topology().performance >= 1 and hs.topology() is hs.topology()


# --- limits (commit_limit_pct, cpu_speed_min_pct) and weighted cores --------------------------------------------------


def _three(monkeypatch, best=300.0, **reading):
    clock = [100.0]
    monkeypatch.setattr(hs.time, "monotonic", lambda: clock[0])
    clock[0] = _feed(*[reading] * 3)
    hs._state["best"] = best
    return clock


def test_commit_limit_needs_three_readings(monkeypatch):
    clock = _three(monkeypatch, commit_pct=93.0)
    assert "commit_limit_pct=90" in hs.hold_reason(90, 0)
    assert hs.hold_reason(0, 0) is None and hs.hold_reason(95, 0) is None
    hs._state["recent"] = hs._state["recent"][:2]
    assert hs.hold_reason(90, 0) is None
    clock[0] += 500.0
    assert hs.hold_reason(90, 0) is None  # stale readings hold nothing


@pytest.mark.parametrize(("cpu", "perf", "held"), [(95.0, 200.0, True), (95.0, 290.0, False), (40.0, 200.0, False)])
def test_speed_limit_holds_only_a_full_and_slow_cpu(monkeypatch, cpu, perf, held):
    _three(monkeypatch, cpu_pct=cpu, cpu_perf_pct=perf)
    assert bool(hs.hold_reason(0, 80)) is held


def test_unknown_signals_never_hold(monkeypatch):
    _three(monkeypatch, best=None)
    assert hs.hold_reason(1, 100) is None


def test_the_filter_lets_one_task_start_when_nothing_runs(monkeypatch):
    _three(monkeypatch, commit_pct=99.0)
    node = SimpleNamespace(node_id=filters.MASTER_NODE_ID)
    ctx = SimpleNamespace(
        force=False, cpu_temp_max_c=0.0, pause_on_battery=False, slow_host_sec=0.0, n_running=1,
        commit_limit_pct=90.0, cpu_speed_min_pct=0.0,
    )  # fmt: skip
    out = filters.filter_host(node, ctx)
    assert not out.ok and out.code == tqerr.BLOCK_HOST and "commit" in out.reason
    ctx.n_running = 0
    assert filters.filter_host(node, ctx).ok


def _budget(mode: str, ema: float = 0.0) -> resources.ResourceBudget:
    hs._state["topology"] = hs.Topology(performance=6, smt=6, efficient=8, low_power=2)
    system = {"cpu_total_cores": 22, "ram_total_gib": 1e6, "cpu_used_cores_ema": ema}
    return resources.ResourceBudget(system, {"cpu_limit_pct": 100, "cpu_capacity_mode": mode, "ram_limit_pct": 100})


def test_weighted_cores_limit_what_runs_together():
    logical, weighted = _budget("logical"), _budget("weighted")
    for b in (logical, weighted):
        b.reserve(8, 0, 0)
    assert logical.fits(8, 0, 0.1)[0]
    ok, reason = weighted.fits(8, 0, 0.1)
    assert not ok and "limit is 11.9" in reason and weighted.fits(3, 0, 0.1)[0]


def test_weighted_cores_never_lock_out_a_wide_task_or_an_empty_queue():
    assert _budget("weighted").fits(20, 0, 0.1)[0]  # more threads than the weighted total: runs alone
    full = _budget("weighted", ema=20.0)  # all but the low-power cores busy
    assert full.cpu_ema == pytest.approx(11.9)
    assert full.fits(1, 0, 0.1)[0]
    full.reserve(4, 0, 0)
    assert full.fits(4, 0, 0.1)[0] and not full.fits(9, 0, 0.1)[0]


def test_health_shows_no_presence():
    now = _feed({"cpu_pct": 50.0, "user_idle_sec": 3.0, "locked": 0})
    hs._state["last"]["at"] = hs.time.monotonic()
    assert now and hs.public()["cpu_pct"] == 50.0 and not {"user_idle_sec", "locked"} & set(hs.public())
