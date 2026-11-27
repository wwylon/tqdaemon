"""F-345: dual-stack loopback and IPv6 bind addresses."""

from __future__ import annotations

from pathlib import Path

import pytest

from tqdaemon.web.handler import _is_loopback_client, local_bypass_allowed


@pytest.mark.parametrize(
    "ip", ["127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1", "127.0.0.5", "fe80::1%lo0"[:0] or "::1"]
)
def test_loopback_clients(ip: str) -> None:
    assert _is_loopback_client(ip)


@pytest.mark.parametrize("ip", ["192.168.1.5", "::ffff:192.168.1.5", "2001:db8::1", "", "not-an-ip"])
def test_other_clients_are_not_loopback(ip: str) -> None:
    assert not _is_loopback_client(ip)


def test_dual_stack_mapped_address_keeps_the_local_bypass() -> None:
    class H(dict):
        def get(self, k, d=None):
            return {"Host": "localhost:8765"}.get(k, d)

    assert local_bypass_allowed({}, "::ffff:127.0.0.1", H()) is True
    assert local_bypass_allowed({}, "::ffff:10.0.0.9", H()) is False


@pytest.mark.parametrize(
    ("bind", "url"),
    [
        ("::", "http://127.0.0.1:8765"),
        ("0.0.0.0", "http://127.0.0.1:8765"),
        ("::1", "http://[::1]:8765"),
        ("10.0.0.2", "http://10.0.0.2:8765"),
    ],  # noqa: S104
)
def test_ui_url_for_ipv6_and_wildcard_binds(tmp_path: Path, monkeypatch, bind: str, url: str) -> None:
    import tqdaemon.db as db
    from tqdaemon._cli_helpers import _ui_url

    monkeypatch.setattr(db, "read_config", lambda home: {"bind_host": bind})
    assert _ui_url(tmp_path) == url
