"""F-356: the watchdog reports a foreign listener on the daemon's port once per distinct conflict."""

from __future__ import annotations

from tqdaemon.tick_watchdog import TickWatchdog


def test_conflict_reported_once_then_again_after_it_clears() -> None:
    found: list[list[tuple[int, str]]] = []
    holders: list[tuple[int, str]] = []
    wd = TickWatchdog(port=8765, on_port_conflict=found.append, port_check=lambda _p: list(holders))

    assert wd.check_port() is False and found == []  # nothing else on the port

    holders.append((4242, "python -m http.server 8765"))
    assert wd.check_port() is True
    assert wd.check_port() is False  # same holder: no repeat
    assert len(found) == 1 and found[0][0][0] == 4242

    holders.clear()
    assert wd.check_port() is False  # conflict cleared, re-armed
    holders.append((4242, "python -m http.server 8765"))
    assert wd.check_port() is True and len(found) == 2


def test_notifier_failure_does_not_break_the_watchdog() -> None:
    def boom(_h) -> None:
        raise RuntimeError("inbox full")

    wd = TickWatchdog(port=1, on_port_conflict=boom, port_check=lambda _p: [(1, "x")])
    assert wd.check_port() is True
