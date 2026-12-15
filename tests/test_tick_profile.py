"""tick_profile: per-phase tick timings, daemon CPU and watchdog counts for /api/health and tq doctor."""

from __future__ import annotations

import pytest

from tqdaemon import tick_profile


@pytest.fixture(autouse=True)
def _clean():
    tick_profile.reset()
    yield
    tick_profile.reset()


def test_phases_report_percentiles_in_ms() -> None:
    for ms in range(1, 101):
        tick_profile.record("yaml_sync", ms / 1000)
    p = tick_profile.snapshot()["tick_phases"]["yaml_sync"]
    assert p["n"] == 100 and p["last_ms"] == 100.0 and p["max_ms"] == 100.0
    assert 49 <= p["p50_ms"] <= 51 and 94 <= p["p95_ms"] <= 96


def test_phase_context_records_even_when_the_block_raises() -> None:
    with pytest.raises(RuntimeError), tick_profile.phase("admission"):
        raise RuntimeError("boom")
    assert tick_profile.snapshot()["tick_phases"]["admission"]["n"] == 1


def test_only_the_last_samples_are_kept() -> None:
    for _ in range(tick_profile._KEEP + 50):
        tick_profile.record("cron", 0.001)
    assert tick_profile.snapshot()["tick_phases"]["cron"]["n"] == tick_profile._KEEP


def test_cpu_needs_two_samples_and_counters_add_up() -> None:
    assert tick_profile.sample_cpu() is None
    sum(i * i for i in range(200_000))  # burn a little CPU
    assert tick_profile.sample_cpu() is not None
    tick_profile.count("watchdog_http_fail")
    tick_profile.count("watchdog_http_fail")
    snap = tick_profile.snapshot()
    assert snap["events"] == {"watchdog_http_fail": 2} and snap["cpu_pct_one_core"] >= 0


def test_watchdog_counts_its_dumps() -> None:
    from tqdaemon.tick_watchdog import TickWatchdog

    t = [0.0]
    wd = TickWatchdog(stall_sec=10, dump=lambda s: None, clock=lambda: t[0])
    wd.beat()
    t[0] = 11.0
    assert wd.check() and not wd.check()  # one dump per stall
    assert tick_profile.snapshot()["events"] == {"watchdog_tick_stall": 1}
