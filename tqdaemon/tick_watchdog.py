"""Scheduler-tick + HTTP self-probe watchdog (audit 2026-11b Wave 0.1 / F-268).

The daemon once answered ``tq doctor`` with "pid live but http failed" while the host was overloaded
(nvidia-smi probes timing out for minutes). A stalled tick leaves no trace in daemon.log, so this thread
logs a stack dump of every thread once per stall — evidence for the next diagnosis, never a restart.

F-268: also probe the daemon's own ``/api/status``. Two consecutive probe failures dump all threads
even when the tick itself is still beating (HTTP thread-pool / SQLite lock starvation).
"""

from __future__ import annotations

import faulthandler
import logging
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from tqdaemon import host_load, tick_profile

_log = logging.getLogger(__name__)


def _default_dump(stalled_sec: float) -> None:
    print(
        f"[queue] WATCHDOG: scheduler tick has not finished for {stalled_sec:.0f}s; dumping all threads",
        file=sys.stderr,
        flush=True,
    )
    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)


def _default_http_dump(failures: int) -> None:
    print(
        f"[queue] WATCHDOG: HTTP self-probe failed {failures}x; dumping all threads",
        file=sys.stderr,
        flush=True,
    )
    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)


class TickWatchdog:
    def __init__(
        self,
        *,
        stall_sec: float = 120.0,
        check_sec: float = 15.0,
        dump: Callable[[float], None] = _default_dump,
        clock: Callable[[], float] = time.monotonic,
        status_url: str | None = None,
        http_fail_limit: int = 2,
        http_timeout_sec: float = 3.0,
        http_dump: Callable[[int], None] = _default_http_dump,
        http_get: Callable[[str, float], None] | None = None,
        port: int | None = None,
        on_port_conflict: Callable[[list[tuple[int, str]]], None] | None = None,
        port_check: Callable[[int], list[tuple[int, str]]] | None = None,
    ) -> None:
        self.stall_sec = stall_sec
        # F-356: another process on our port splits requests between us and it (Windows co-bind, or a stray server
        # after a restart). Report once per distinct set of holders.
        self.port = port
        self._on_port_conflict = on_port_conflict
        self._port_check = port_check or _foreign_listeners
        self._conflict_seen: tuple[int, ...] = ()
        self.check_sec = check_sec
        self._dump = dump
        self._clock = clock
        self._last = clock()
        self._dumped = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.status_url = status_url
        self.http_fail_limit = max(1, int(http_fail_limit))
        self.http_timeout_sec = float(http_timeout_sec)
        self._http_dump = http_dump
        self._http_get = http_get or _probe_status
        self._http_fails = 0
        self._http_dumped = False

    def beat(self) -> None:
        """Called by the tick loop each iteration; re-arms the one-shot dump."""
        self._last = self._clock()
        self._dumped = False

    def check(self) -> bool:
        """Dump once when no beat arrived for ``stall_sec``. Returns True when it dumped."""
        stalled = self._clock() - self._last
        if stalled >= self.stall_sec and not self._dumped:
            self._dumped = True
            tick_profile.count("watchdog_tick_stall")
            try:
                self._dump(stalled)
            except Exception:  # noqa: BLE001 - diagnostics must never take the daemon down
                _log.debug("watchdog dump failed", exc_info=True)
            return True
        return False

    def check_http(self) -> bool:
        """F-268: probe ``status_url``; dump after ``http_fail_limit`` consecutive failures."""
        if not self.status_url:
            return False
        t0 = time.monotonic()
        try:
            self._http_get(self.status_url, self.http_timeout_sec)
            host_load.record_probe(time.monotonic() - t0)
            tick_profile.record("http_self_probe", time.monotonic() - t0)
            self._http_fails = 0
            self._http_dumped = False
            return False
        except Exception:  # noqa: BLE001 - any probe failure counts
            host_load.record_probe(None)
            self._http_fails += 1
            _log.debug("HTTP self-probe failed (%s)", self._http_fails, exc_info=True)
        if self._http_fails >= self.http_fail_limit and not self._http_dumped:
            self._http_dumped = True
            tick_profile.count("watchdog_http_fail")
            try:
                self._http_dump(self._http_fails)
            except Exception:  # noqa: BLE001 - diagnostics must never take the daemon down
                _log.debug("HTTP watchdog dump failed", exc_info=True)
            return True
        return False

    def check_port(self) -> bool:
        """F-356: True when a foreign listener is newly seen on our port (calls ``on_port_conflict`` once)."""
        if not self.port:
            return False
        try:
            holders = self._port_check(self.port)
        except Exception:  # noqa: BLE001 - diagnostics must never take the daemon down
            _log.debug("port check failed", exc_info=True)
            return False
        seen = tuple(sorted(p for p, _c in holders))
        if not seen:
            self._conflict_seen = ()
            return False
        if seen == self._conflict_seen:
            return False
        self._conflict_seen = seen
        print(
            f"[queue] ERROR: port {self.port} is also held by "
            + ", ".join(f"pid {p} ({c})" for p, c in holders)
            + "; requests may reach the wrong server. Stop it or change web_port.",
            file=sys.stderr,
            flush=True,
        )
        if self._on_port_conflict is not None:
            try:
                self._on_port_conflict(holders)
            except Exception:  # noqa: BLE001 - a failing notifier must not stop the watchdog
                _log.debug("port conflict notifier failed", exc_info=True)
        return True

    def start(self) -> None:
        if self._thread is not None:
            return

        def _loop() -> None:
            ticks = 0
            while not self._stop.wait(self.check_sec):
                self.check()
                self.check_http()
                ticks += 1
                if ticks % 4 == 0:  # ~1/min at the default 15 s
                    self.check_port()

        self._thread = threading.Thread(target=_loop, name="tq-tick-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def _foreign_listeners(port: int) -> list[tuple[int, str]]:
    import os

    from tqdaemon.netutil import foreign_listeners

    return foreign_listeners(port, exclude_pid=os.getpid())


def _probe_status(url: str, timeout: float) -> None:
    req = urllib.request.Request(url, method="GET")  # noqa: S310 - loopback self-probe only
    try:
        with urllib.request.urlopen(req, timeout=timeout):  # noqa: S310 - loopback self-probe
            pass
    except urllib.error.HTTPError as exc:
        with exc:
            # Token required or host not allowed: our server answered, so it is not stuck. A 404 is some other program.
            if exc.code not in (401, 403, 421):
                raise
