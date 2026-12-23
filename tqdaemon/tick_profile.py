"""Where the daemon's own time goes: per-phase scheduler-tick timings, daemon CPU and watchdog counts.

The scheduler tick, sampling threads and the tick watchdog record into this module; ``/api/health`` (key
``daemon``) and ``tq doctor`` read :func:`snapshot`. Everything is in memory and resets with the daemon, so it
answers "is the daemon slow, or the host?" for the current run without touching disk or SQLite.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

_KEEP = 240  # samples per phase: ~2 h of 30 s ticks
_lock = threading.Lock()
_phases: dict[str, deque[float]] = {}
_counters: dict[str, int] = {}
# started: monotonic start; cpu0: (monotonic, process CPU seconds) at the last CPU sample; cpu_pct: last reading.
_cpu: dict[str, Any] = {"started": time.monotonic(), "cpu0": None, "cpu_pct": None}


def record(phase: str, seconds: float) -> None:
    with _lock:
        q = _phases.get(phase)
        if q is None:
            q = _phases[phase] = deque(maxlen=_KEEP)
        q.append(seconds)


@contextmanager
def phase(name: str) -> Iterator[None]:
    """Time a block as ``name`` (exceptions still record the time spent)."""
    t0 = time.perf_counter()
    try:
        yield
    finally:
        record(name, time.perf_counter() - t0)


def count(event: str, n: int = 1) -> None:
    with _lock:
        _counters[event] = _counters.get(event, 0) + n


def _process_cpu_sec() -> float:
    t = os.times()
    return t.user + t.system


def sample_cpu() -> float | None:
    """Daemon CPU since the previous call, in % of one core (None on the first call)."""
    now, cpu = time.monotonic(), _process_cpu_sec()
    with _lock:
        prev, _cpu["cpu0"] = _cpu["cpu0"], (now, cpu)
        if prev is not None and now - prev[0] > 0:
            _cpu["cpu_pct"] = round(100.0 * (cpu - prev[1]) / (now - prev[0]), 1)
        return _cpu["cpu_pct"]


def sample_cpu_value() -> float | None:
    """The last CPU reading, without taking a new sample."""
    with _lock:
        return _cpu["cpu_pct"]


# Request latency per API route since the daemon started: api_usage stores only the average and the maximum, which
# hide what a typical call costs.
_API_KEEP = 256
_API_MAX_OPS = 300
_api: dict[str, deque[float]] = {}


def record_api(op: str, ms: float) -> None:
    with _lock:
        q = _api.get(op)
        if q is None:
            if len(_api) >= _API_MAX_OPS:
                return
            q = _api[op] = deque(maxlen=_API_KEEP)
        q.append(ms)


def api_latency(limit: int = 30) -> list[dict[str, Any]]:
    """p50 / p95 of the last calls of each route, slowest p95 first."""
    with _lock:
        ops = {k: sorted(v) for k, v in _api.items() if v}
    rows = [
        {"op": op, "n": len(v), "p50_ms": round(_pct(v, 0.5), 1), "p95_ms": round(_pct(v, 0.95), 1)}
        for op, v in ops.items()
    ]
    rows.sort(key=lambda r: r["p95_ms"], reverse=True)
    return rows[:limit]


def _pct(sorted_vals: list[float], q: float) -> float:
    i = min(len(sorted_vals) - 1, round(q * (len(sorted_vals) - 1)))
    return sorted_vals[i]


def snapshot() -> dict[str, Any]:
    with _lock:
        phases = {k: list(v) for k, v in _phases.items()}
        counters = dict(_counters)
        cpu_pct = _cpu["cpu_pct"]
    up = time.monotonic() - _cpu["started"]
    out: dict[str, Any] = {}
    for name, vals in sorted(phases.items()):
        if not vals:
            continue
        s = sorted(vals)
        out[name] = {
            "n": len(s),
            "last_ms": round(vals[-1] * 1000, 1),
            "p50_ms": round(_pct(s, 0.5) * 1000, 1),
            "p95_ms": round(_pct(s, 0.95) * 1000, 1),
            "max_ms": round(s[-1] * 1000, 1),
        }
    return {
        "uptime_sec": round(up),
        "cpu_pct_one_core": cpu_pct,
        "cpu_pct_avg_one_core": round(100.0 * _process_cpu_sec() / up, 1) if up > 0 else None,
        "tick_phases": out,
        "events": counters,
        "api_latency": api_latency(10),
    }


def reset() -> None:
    """Test helper."""
    with _lock:
        _phases.clear()
        _api.clear()
        _counters.clear()
        _cpu.update(started=time.monotonic(), cpu0=None, cpu_pct=None)
