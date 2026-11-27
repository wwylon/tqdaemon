"""F-298: DNS-rebinding guard for the open (no auth_token) API."""

from __future__ import annotations

from tqdaemon.web.handler import host_gate_ok


def test_rebound_name_refused_without_token() -> None:
    assert host_gate_ok({}, "evil.example:8765") is False
    assert host_gate_ok({"auth_token": ""}, "attacker.com") is False


def test_local_names_and_ips_accepted() -> None:
    for h in ("localhost:8765", "127.0.0.1:8765", "[::1]:8765", "192.168.1.5:8765", "x.localhost"):
        assert host_gate_ok({}, h) is True


def test_token_is_the_gate_when_set() -> None:
    assert host_gate_ok({"auth_token": "secret"}, "master.example.com:8765") is True


def test_allowed_hosts_extends() -> None:
    cfg = {"allowed_hosts": "tq.lan, Master.Example.com"}
    assert host_gate_ok(cfg, "tq.lan:8765") is True
    assert host_gate_ok(cfg, "master.example.com") is True
    assert host_gate_ok(cfg, "evil.com") is False


def test_missing_host_header_refused_without_token() -> None:
    assert host_gate_ok({}, "") is False
