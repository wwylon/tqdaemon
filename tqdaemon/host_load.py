"""Slow-host admission limit (config ``slow_host_sec``).

The tick watchdog times the daemon's own ``/api/status`` every ~15 s and records it here. When the machine is so
loaded that this takes ``slow_host_sec`` or longer twice in a row (a failed probe counts as slow), new tasks wait
(``tq.block.host``) while anything is running; four fast probes in a row (under half the limit) lift the hold.
Running tasks are never stopped by this.
"""

from __future__ import annotations

import threading
from collections import deque

_SLOW_IN_A_ROW = 2
_FAST_IN_A_ROW = 4

_lock = threading.Lock()
_samples: deque[float | None] = deque(maxlen=_FAST_IN_A_ROW)
# "slow": hold active; "limit": last slow_host_sec seen by admission (probes update the hold against it).
# Cleared in place by tqdaemon._caches, so every read has a default.
_state: dict[str, float | bool] = {}


def record_probe(latency_sec: float | None) -> None:
    """One self-probe: seconds it took, or None when it failed."""
    with _lock:
        _samples.append(latency_sec)
        _update(float(_state.get("limit", 0.0)))


def _update(limit: float) -> None:
    """Move the hold state on the samples so far (caller holds ``_lock``)."""
    if limit <= 0:
        return
    recent = list(_samples)
    if len(recent) >= _SLOW_IN_A_ROW and all(_is_slow(s, limit) for s in recent[-_SLOW_IN_A_ROW:]):
        _state["slow"] = True
    elif len(recent) >= _FAST_IN_A_ROW and all(s is not None and s < limit / 2 for s in recent):
        _state["slow"] = False


def _is_slow(sample: float | None, limit: float) -> bool:
    return sample is None or sample >= limit


def slow_reason(limit_sec: float) -> str | None:
    """Why new tasks should wait, or None. ``limit_sec`` <= 0 turns the limit off."""
    if limit_sec <= 0:
        return None
    with _lock:
        _state["limit"] = limit_sec
        _update(limit_sec)
        if not _state.get("slow"):
            return None
        last = _samples[-1] if _samples else None
    took = "failed" if last is None else f"took {last:.1f} s"
    return f"machine is slow: the daemon's self-check {took} (limit slow_host_sec={limit_sec:g})"


def reset() -> None:
    """Test helper."""
    with _lock:
        _samples.clear()
        _state.clear()
