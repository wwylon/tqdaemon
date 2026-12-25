"""Config ``slow_host_sec``: no new starts while the daemon's own self-check is slow and something already runs."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tqdaemon import errors as tqerr
from tqdaemon import filters, host_load
from tqdaemon.tick_watchdog import TickWatchdog


@pytest.fixture(autouse=True)
def _fresh():
    host_load.reset()
    yield
    host_load.reset()


def _ctx(limit: float, running: int, force: bool = False):
    return SimpleNamespace(
        force=force,
        cpu_temp_max_c=0.0,
        pause_on_battery=False,
        slow_host_sec=limit,
        n_running=running,
        commit_limit_pct=0.0,
        cpu_speed_min_pct=0.0,
    )


_NODE = SimpleNamespace(node_id=filters.MASTER_NODE_ID)


def test_two_slow_probes_hold_and_four_fast_release() -> None:
    host_load.record_probe(3.0)
    assert host_load.slow_reason(2.0) is None  # one slow probe is not enough
    host_load.record_probe(None)  # a failed probe counts as slow
    assert "failed" in (host_load.slow_reason(2.0) or "")
    for _ in range(3):
        host_load.record_probe(0.1)
        assert host_load.slow_reason(2.0) is not None  # stays held until four fast probes
    host_load.record_probe(0.1)
    assert host_load.slow_reason(2.0) is None


def test_middling_probes_keep_the_current_state() -> None:
    host_load.slow_reason(2.0)  # admission has seen the limit
    for s in (3.0, 3.0, 1.5, 1.5, 1.5, 1.5):  # 1.5 is under the limit but not under half of it
        host_load.record_probe(s)
    assert host_load.slow_reason(2.0) is not None


def test_off_and_filter_rules() -> None:
    host_load.record_probe(9.0)
    host_load.record_probe(9.0)
    assert host_load.slow_reason(0) is None
    out = filters.filter_host(_NODE, _ctx(2.0, running=1))
    assert not out.ok and out.code == tqerr.BLOCK_HOST and "slow_host_sec" in out.reason
    assert filters.filter_host(_NODE, _ctx(2.0, running=0)).ok  # nothing running: one task may always start
    assert filters.filter_host(_NODE, _ctx(2.0, running=1, force=True)).ok
    assert filters.filter_host(SimpleNamespace(node_id="worker-1"), _ctx(2.0, running=1)).ok


def test_watchdog_records_probe_times() -> None:
    calls = iter([None, RuntimeError("timeout")])

    def get(_url: str, _timeout: float) -> None:
        exc = next(calls)
        if exc:
            raise exc

    wd = TickWatchdog(status_url="http://x/api/status", http_get=get, http_dump=lambda n: None)
    wd.check_http()
    wd.check_http()
    assert list(host_load._samples)[-1] is None and isinstance(list(host_load._samples)[0], float)


def test_config_context_reads_the_key() -> None:
    occ = {
        "n_running": 0,
        "has_exclusive": False,
        "n_running_by_proj": {},
        "cpu_by_proj": {},
        "ram_by_proj": {},
        "gpu_by_proj": {},
        "total_cpu_declared": 0,
        "total_ram_declared": 0,
    }
    assert filters.build_filter_context(occ, {"slow_host_sec": "2.5"}).slow_host_sec == 2.5


def test_get_config_falls_back_to_defaults_for_unseeded_keys(tmp_path) -> None:
    """A default added without a schema bump is never written to the table; readers still see it."""
    from tqdaemon.db import get_config, open_db, set_config

    conn = open_db(tmp_path / "q.db")
    conn.execute("DELETE FROM config WHERE key = 'slow_host_sec'")
    conn.commit()
    set_config(conn, "pause_on_battery", 0)  # bumps the config cache generation
    assert get_config(conn)["slow_host_sec"] == 2.0
    set_config(conn, "slow_host_sec", 0)
    assert get_config(conn)["slow_host_sec"] == 0  # a stored value wins
    conn.close()
