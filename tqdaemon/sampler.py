"""Resource sampling on its own thread, so a slow host never stalls the scheduler tick.

psutil calls (process trees, per-process CPU and memory), ``nvidia-smi`` probes and the host working-set walk
block for seconds to minutes when the host is paging or every core is busy. Done on the tick, that stalled
admission, reaping and the HTTP API (stack dumps 2026-12-10/11). This thread does that work instead and writes
only in-memory fields of each run; the tick and heartbeat read them and do the SQLite writes.

When a sample is late the tick keeps the previous values (``tick_profile`` counts ``sampler_late``).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from tqdaemon import host_signals, resources, tick_profile

_log = logging.getLogger(__name__)


class RunSampler(threading.Thread):
    def __init__(
        self,
        active_runs: dict,
        *,
        interval: Callable[[], float],
        heartbeat: Callable[[], float],
        children_map: Callable[[], dict[int, list[int]]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(name="tq-sampler", daemon=True)
        self._runs = active_runs
        self._interval = interval
        self._heartbeat = heartbeat
        if children_map is None:
            from tqdaemon.runner import build_process_children_map

            children_map = build_process_children_map
        self._children_map = children_map
        self._clock = clock
        self._halt = threading.Event()
        self._last_heartbeat = 0.0
        self.last_pass_at: float | None = None

    def stop(self) -> None:
        self._halt.set()

    def fresh(self, max_age: float) -> bool:
        return self.last_pass_at is not None and self._clock() - self.last_pass_at <= max_age

    def run_once(self) -> None:
        """One pass: every run's tree (+ GPU and active CPU when the heartbeat is due), then the host walk."""
        t0 = self._clock()
        runs: list[Any] = list(self._runs.values())
        heartbeat = t0 - self._last_heartbeat >= self._heartbeat()
        if heartbeat:
            self._last_heartbeat = t0
        cmap = self._children_map() if runs else None
        for run in runs:
            try:
                run.sample(cmap, heartbeat=heartbeat)
            except Exception:  # noqa: BLE001 - one run's sampling error must not stop the others
                _log.debug("sampling %s failed", getattr(run, "key", run), exc_info=True)
        try:
            resources.refresh_working_sets()
        except Exception:  # noqa: BLE001 - host RAM falls back to physical used
            _log.debug("working-set walk failed", exc_info=True)
        host_signals.collect()
        self.last_pass_at = self._clock()
        tick_profile.record("sampler_pass", self.last_pass_at - t0)

    def run(self) -> None:
        resources.set_background_walker(True)
        try:
            while not self._halt.is_set():
                t0 = self._clock()
                self.run_once()
                self._halt.wait(max(0.5, self._interval() - (self._clock() - t0)))
        finally:
            resources.set_background_walker(False)
