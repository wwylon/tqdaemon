"""Phase 1 audit fixes: standby frees its port, journal exit mapping, service-block code cache."""

from __future__ import annotations

import socket
from pathlib import Path

from tqdaemon.admit_context import AdmitProjectCaches
from tqdaemon.daemon import _stop_standby_server
from tqdaemon.db import open_db
from tqdaemon.web import start_standby_server
from tqdaemon.worker import _journal_exit_status


def test_journal_exit_status_maps_cooperative_suspend() -> None:
    assert _journal_exit_status(0) == "completed"
    assert _journal_exit_status(75) == "suspended"
    assert _journal_exit_status(1) == "failed"


def test_standby_server_releases_port_for_promote(tmp_path: Path) -> None:
    conn = open_db(tmp_path / "q.db")
    t = start_standby_server(conn, tmp_path, port=0, bind_host="127.0.0.1")
    port = t.server.server_address[1]
    _stop_standby_server(t)
    assert not t.is_alive()
    # The promoted master must be able to bind the same port right away.
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
    finally:
        s.close()
        conn.close()


def test_service_cache_hit_keeps_probe_code(monkeypatch) -> None:
    import tqdaemon.scheduler as sched

    monkeypatch.setattr(sched, "check_services_cached", lambda *a, **k: ("db down", "tq.block.service_custom"))
    c = AdmitProjectCaches()
    first = c.services('["db"]')
    second = c.services('["db"]')  # cache hit
    assert first == second == ("db down", "tq.block.service_custom")


def test_pre_admit_gate_order_and_force_bypass() -> None:
    from tqdaemon import errors as tqerr
    from tqdaemon.scheduler import _pre_admit_gate

    base = dict(
        drain=None,
        admit_frozen=False,
        admit_frozen_reason="",
        host_cpu_blocked=False,
        host_cpu_reason="",
        scavenger_contended_by=None,
    )
    k = ("p", "t")
    assert _pre_admit_gate(k, force=False, **base) is None
    drain = (("p", "x"), None)
    code, why = _pre_admit_gate(k, force=False, **{**base, "drain": drain, "admit_frozen": True})
    assert code == tqerr.BLOCK_EXCLUSIVE and "draining" in why  # drain wins over the freeze
    assert _pre_admit_gate(("q", "t"), force=False, **{**base, "drain": (("p", "x"), "p")}) is None
    assert _pre_admit_gate(k, force=False, **{**base, "admit_frozen": True}) == (tqerr.BLOCK_RESOURCES, "")
    assert _pre_admit_gate(k, force=True, **{**base, "drain": drain, "host_cpu_blocked": True}) is None
    code, why = _pre_admit_gate(k, force=False, **{**base, "scavenger_contended_by": "a/b"})
    assert code == tqerr.BLOCK_SCAVENGER and "a/b" in why


def test_last_run_peak_prefers_private() -> None:
    from tqdaemon.scheduler import _last_run_peak_gib

    assert _last_run_peak_gib(None) == 0.0
    assert _last_run_peak_gib({"peak_private_gib": 2.0, "peak_ram_gib": 5.0}) == 2.0
    assert _last_run_peak_gib({"peak_private_gib": None, "peak_ram_gib": 5.0}) == 5.0
