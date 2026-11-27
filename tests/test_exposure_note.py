"""F-299: doctor/startup say so when the daemon is reachable from the network."""

from __future__ import annotations

from tqdaemon.netutil import exposure_note


def test_loopback_has_no_note() -> None:
    assert exposure_note("127.0.0.1", True) is None
    assert exposure_note("localhost", False) is None
    assert exposure_note("::1", False) is None


def test_lan_bind_with_token_warns_and_names_the_fix() -> None:
    note = exposure_note("0.0.0.0", True)  # noqa: S104
    assert note and "127.0.0.1" in note and "EMPTY" not in note


def test_lan_bind_without_token_is_loud() -> None:
    note = exposure_note("0.0.0.0", False)  # noqa: S104
    assert note and "EMPTY" in note
