"""What the host itself reports: CPU speed and power, memory commit, disk load, core types, user presence.

``collect()`` runs on the sampler thread (:mod:`tqdaemon.sampler`), never on the scheduler tick, and keeps the last
reading in memory. ``store_minute()`` (tick) writes one averaged row a minute to ``host_samples``, which
``tq report host`` reads. Every signal is ``None`` where the platform or this machine does not offer it, and a failed
reading never raises.

CPU speed: Windows reports it relative to the *base* clock, so a laptop held back by its power limit still reads far
above 100 %. ``speed_pct`` therefore compares it with the best speed this machine kept up while busy.

Presence is only "seconds since the last key or mouse input" and "session locked": no program names, no window titles.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import psutil

_log = logging.getLogger(__name__)

COLLECT_SEC = 10.0  # rates are averages over this long
STORE_SEC = 60.0
KEEP_DAYS = 60
BUSY_PCT = 85.0  # "the CPU is full" for speed comparisons
_MIN_BUSY_MINUTES = 30  # fewer busy minutes than this say nothing about the best speed
FRESH_SEC = 60.0
_HOLD_READINGS = 3

SIGNALS = (
    "cpu_pct",
    "cpu_perf_pct",
    "cpu_power_w",
    "commit_pct",
    "ram_pct",
    "temp_c",
    "disk_busy_pct",
    "user_idle_sec",
    "locked",
)

_READ_ERRORS = (OSError, AttributeError, ValueError, KeyError, psutil.Error, ctypes.ArgumentError)

_lock = threading.Lock()
# last: newest reading; recent: the newest three; window: readings since the last stored row; best: best sustained cpu_perf_pct while busy.
_state: dict[str, Any] = {}


# --- readers ---------------------------------------------------------------------------------------------------------


class _PdhValue(ctypes.Structure):
    _fields_ = [("status", ctypes.c_uint32), ("value", ctypes.c_double)]


class _PdhItem(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("v", _PdhValue)]


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint32),
        ("load", ctypes.c_uint32),
        *[(n, ctypes.c_uint64) for n in ("phys", "phys_free", "commit", "commit_free", "virt", "virt_free", "ext")],
    ]


class _LastInput(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("tick", ctypes.c_uint32)]


_PDH_DOUBLE = 0x200
_PDH_NOCAP100 = 0x8000
_COUNTERS = {
    "cpu_pct": r"\Processor Information(_Total)\% Processor Time",
    "cpu_perf_pct": r"\Processor Information(_Total)\% Processor Performance",
    "disk_idle": r"\PhysicalDisk(*)\% Idle Time",
    "power_mw": r"\Energy Meter(*)\Power",
    "temp_k": r"\Thermal Zone Information(*)\Temperature",
}


class WindowsReader:
    """Performance counters (PDH) and three Win32 calls. No admin rights, no extra package."""

    def __init__(self) -> None:
        self._pdh = ctypes.WinDLL("pdh")  # type: ignore[attr-defined]
        self._query = ctypes.c_void_p()
        self._counters: dict[str, ctypes.c_void_p] = {}
        if self._pdh.PdhOpenQueryW(None, 0, ctypes.byref(self._query)) != 0:
            raise OSError("PdhOpenQuery failed")
        for name, path in _COUNTERS.items():
            handle = ctypes.c_void_p()
            if self._pdh.PdhAddEnglishCounterW(self._query, path, None, ctypes.byref(handle)) == 0:
                self._counters[name] = handle
        self._pdh.PdhCollectQueryData(self._query)  # rates need a first sample to compare with

    def _items(self, name: str) -> dict[str, float]:
        """Every instance of a counter; {} when the machine has none (yet)."""
        handle = self._counters.get(name)
        if handle is None:
            return {}
        size, count = ctypes.c_uint32(0), ctypes.c_uint32(0)
        fmt = _PDH_DOUBLE | _PDH_NOCAP100
        call = self._pdh.PdhGetFormattedCounterArrayW
        call(handle, fmt, ctypes.byref(size), ctypes.byref(count), None)
        if not size.value:
            return {}
        buf = ctypes.create_string_buffer(size.value)
        if call(handle, fmt, ctypes.byref(size), ctypes.byref(count), buf) != 0:
            return {}
        items = ctypes.cast(buf, ctypes.POINTER(_PdhItem))
        return {str(items[i].name): items[i].v.value for i in range(count.value) if items[i].v.status in (0, 1)}

    def read(self) -> dict[str, Any]:
        self._pdh.PdhCollectQueryData(self._query)
        power = [v for k, v in self._items("power_mw").items() if k.lower().endswith("_pkg")]
        idle = [v for k, v in self._items("disk_idle").items() if k.lower() != "_total"]
        temps = [v - 273.15 for v in self._items("temp_k").values() if v > 273.15]
        return {
            "cpu_pct": next(iter(self._items("cpu_pct").values()), None),
            "cpu_perf_pct": next(iter(self._items("cpu_perf_pct").values()), None),
            "cpu_power_w": sum(power) / 1000.0 if power else None,
            "disk_busy_pct": min(100.0, max(0.0, 100.0 - min(idle))) if idle else None,
            "temp_c": max(temps) if temps else None,
            "commit_pct": self._commit_pct(),
            "user_idle_sec": self._idle_sec(),
            "locked": self._locked(),
        }

    @staticmethod
    def _commit_pct() -> float | None:
        st = _MemoryStatus(length=ctypes.sizeof(_MemoryStatus))
        ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))  # type: ignore[attr-defined]
        return 100.0 * (st.commit - st.commit_free) / st.commit if ok and st.commit else None

    @staticmethod
    def _idle_sec() -> float | None:
        info = _LastInput(size=ctypes.sizeof(_LastInput))
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):  # type: ignore[attr-defined]
            return None
        now = ctypes.windll.kernel32.GetTickCount()  # type: ignore[attr-defined]
        return ((now - info.tick) & 0xFFFFFFFF) / 1000.0  # both wrap after 49.7 days

    @staticmethod
    def _locked() -> int | None:
        """1 locked, 0 unlocked (WTSINFOEX level 1: SessionFlags at byte 16)."""
        wts = ctypes.WinDLL("wtsapi32")  # type: ignore[attr-defined]
        buf, size = ctypes.c_void_p(), ctypes.c_uint32(0)
        current_session, session_info_ex = -1, 25
        if not wts.WTSQuerySessionInformationW(
            None, current_session, session_info_ex, ctypes.byref(buf), ctypes.byref(size)
        ):
            return None
        try:
            flags = int.from_bytes(ctypes.string_at(buf, size.value)[16:20], "little") if size.value >= 20 else -1
        finally:
            wts.WTSFreeMemory(buf)
        return {0: 1, 1: 0}.get(flags)


class PosixReader:
    """The signals psutil offers without extra rights. Presence, power and commit stay unknown."""

    def __init__(self) -> None:
        self._disk: tuple[float, dict[str, int]] | None = None
        psutil.cpu_percent(interval=None)

    def read(self) -> dict[str, Any]:
        sensors = getattr(psutil, "sensors_temperatures", dict)() or {}
        temps = [t.current for n in ("coretemp", "k10temp", "cpu_thermal", "zenpower") for t in sensors.get(n, [])]
        return {
            "cpu_pct": psutil.cpu_percent(interval=None),
            "temp_c": max(temps) if temps else None,
            "disk_busy_pct": self._disk_busy(),
        }

    def _disk_busy(self) -> float | None:
        now = time.monotonic()
        busy = {
            name: int(c.busy_time)
            for name, c in (psutil.disk_io_counters(perdisk=True) or {}).items()
            if hasattr(c, "busy_time")
        }
        prev, self._disk = self._disk, (now, busy)
        if prev is None or not busy or now <= prev[0]:
            return None
        ms = (now - prev[0]) * 1000.0
        return max(min(100.0, max(0.0, 100.0 * (v - prev[1].get(k, v)) / ms)) for k, v in busy.items())


# --- collecting ------------------------------------------------------------------------------------------------------


def collect(now: float | None = None, reader_factory: Callable[[], Any] | None = None) -> dict[str, Any] | None:
    """Take a reading when the last one is ``COLLECT_SEC`` old. Never raises."""
    t = time.monotonic() if now is None else now
    with _lock:
        if _state.get("off") or t - _state.get("at", float("-inf")) < COLLECT_SEC:
            return None
        _state["at"] = t
        reader = _state.get("reader")
    try:
        if reader is None:
            factory = reader_factory or (WindowsReader if sys.platform == "win32" else PosixReader)
            reader = factory()
            with _lock:
                _state["reader"] = reader  # the first reading comes one interval later: rates need two samples
            return None
        values = {k: None for k in SIGNALS} | reader.read()
        values["ram_pct"] = float(psutil.virtual_memory().percent)
    except _READ_ERRORS:  # these signals are optional; without them scheduling works as before
        _log.warning("host signals failed; not read again until the daemon restarts", exc_info=True)
        with _lock:
            _state["off"] = True
            _state.pop("last", None)
        return None
    values["at"] = t
    with _lock:
        _state["last"] = values
        _state["recent"] = [*_state.get("recent", ())[-(_HOLD_READINGS - 1) :], values]
        _state.setdefault("window_from", t)
        _state.setdefault("window", []).append(values)
    return values


def latest(now: float | None = None) -> dict[str, Any] | None:
    """The newest reading, with ``speed_pct``; None when there is none or it is over a minute old."""
    t = time.monotonic() if now is None else now
    with _lock:
        last, best = _state.get("last"), _state.get("best")
    if last is None or t - last["at"] > FRESH_SEC:
        return None
    perf = last["cpu_perf_pct"]
    return {**{k: last[k] for k in SIGNALS}, "speed_pct": 100.0 * perf / best if perf and best else None}


def public() -> dict[str, Any]:
    """Core types and the newest reading for ``/api/health`` - without presence, which stays in the database."""
    reading = latest() or {}
    return {"cores": topology().describe()} | {k: v for k, v in reading.items() if k not in ("user_idle_sec", "locked")}


def hold_reason(commit_limit_pct: float, speed_min_pct: float) -> str | None:
    """Why new tasks should wait, or None. All of the last three readings must agree, so one spike holds nothing."""
    t = time.monotonic()
    with _lock:
        recent, best = list(_state.get("recent") or ()), _state.get("best")
    if len(recent) < _HOLD_READINGS or t - recent[-1]["at"] > FRESH_SEC:
        return None
    commit = [r["commit_pct"] for r in recent]
    if commit_limit_pct > 0 and all(c is not None and c >= commit_limit_pct for c in commit):
        return (
            f"memory committed {commit[-1]:.0f} % (limit commit_limit_pct={commit_limit_pct:g}); "
            "Windows refuses new memory at 100 % even with RAM free"
        )
    if speed_min_pct > 0 and best:
        speeds = [100.0 * (r["cpu_perf_pct"] or best) / best for r in recent]
        if all((r["cpu_pct"] or 0) >= BUSY_PCT and s < speed_min_pct for r, s in zip(recent, speeds, strict=True)):
            return (
                f"the CPU is full and slowed down to {speeds[-1]:.0f} % of its best speed "
                f"(limit cpu_speed_min_pct={speed_min_pct:g})"
            )
    return None


def _mean(values: Iterable[Any]) -> float | None:
    known = [float(v) for v in values if v is not None]
    return round(sum(known) / len(known), 1) if known else None


def store_minute(
    conn: sqlite3.Connection, running: int, declared_cores: Callable[[], float], now: float | None = None
) -> bool:
    """Write the readings of the last minute as one ``host_samples`` row. True when a row was written."""
    t = time.monotonic() if now is None else now
    with _lock:
        window = _state.get("window") or []
        if not window or t - _state["window_from"] < STORE_SEC:
            return False
        _state["window"], _state["window_from"] = [], t
    row = {k: _mean(v[k] for v in window) for k in SIGNALS}
    idle = [v["user_idle_sec"] for v in window if v["user_idle_sec"] is not None]
    row["user_idle_sec"] = round(min(idle), 1) if idle else None  # any input in this minute counts as present
    row["locked"] = window[-1]["locked"]
    conn.execute(
        f"INSERT INTO host_samples (ts, {', '.join(SIGNALS)}, running_tasks, declared_cores) "  # noqa: S608 - fixed names
        f"VALUES (unixepoch(), {', '.join('?' * len(SIGNALS))}, ?, ?)",
        (*(row[k] for k in SIGNALS), running, declared_cores()),
    )
    conn.commit()
    return True


def best_speed(perfs: Iterable[float]) -> float | None:
    """Speed (``cpu_perf_pct``) this machine keeps up while busy: 95th percentile, so one burst does not set it."""
    values = sorted(perfs)
    return values[int(0.95 * (len(values) - 1))] if len(values) >= _MIN_BUSY_MINUTES else None


def refresh_best(conn: sqlite3.Connection) -> None:
    """Learn the best busy speed from the stored rows (daemon start, then hourly)."""
    rows = conn.execute(
        "SELECT cpu_perf_pct FROM host_samples WHERE cpu_pct >= ? AND cpu_perf_pct IS NOT NULL", (BUSY_PCT,)
    ).fetchall()
    best = best_speed(r[0] for r in rows)
    with _lock:
        _state["best"] = best


def prune(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM host_samples WHERE ts < unixepoch('now', ?)", (f"-{KEEP_DAYS} days",))
    conn.commit()


# --- core types ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Topology:
    """Core types. ``smt``: extra hardware threads of the performance cores; ``low_power``: cores without L3 cache."""

    performance: int
    smt: int
    efficient: int
    low_power: int

    @property
    def hybrid(self) -> bool:
        return self.efficient + self.low_power > 0

    def capacity(self) -> float:
        """Full-speed performance cores this CPU is worth when every core is busy."""
        return round(self.performance + SMT_WEIGHT * self.smt + EFFICIENT_WEIGHT * self.efficient, 1)

    def describe(self) -> str:
        parts = [f"{self.performance} performance" if self.hybrid else f"{self.performance}"]
        if self.efficient:
            parts.append(f"{self.efficient} efficient")
        if self.low_power:
            parts.append(f"{self.low_power} low-power")
        return f"{' + '.join(parts)} cores, worth about {self.capacity():g} full ones"


SMT_WEIGHT = 0.25
EFFICIENT_WEIGHT = 0.55  # low-power cores count 0: Windows leaves them idle under load


def parse_topology(cores: bytes, caches: bytes) -> Topology:
    """From the ``GetLogicalProcessorInformationEx`` buffers for cores (relation 0) and caches (relation 2)."""

    def records(buf: bytes) -> Iterable[bytes]:
        off = 0
        while off + 8 <= len(buf):
            size = int.from_bytes(buf[off + 4 : off + 8], "little")
            if size <= 0:
                return
            yield buf[off : off + size]
            off += size

    l3 = 0
    for rec in records(caches):
        if rec[8] == 3:
            l3 |= int.from_bytes(rec[40:48], "little")
    found = [(rec[9], int.from_bytes(rec[32:40], "little")) for rec in records(cores)]
    top = max((eff for eff, _ in found), default=0)
    counts = {"performance": 0, "smt": 0, "efficient": 0, "low_power": 0}
    for eff, mask in found:
        if eff == top:
            counts["performance"] += 1
            counts["smt"] += mask.bit_count() - 1
        elif l3 and not mask & l3:
            counts["low_power"] += 1
        else:
            counts["efficient"] += 1
    return Topology(**counts)


def _windows_topology() -> Topology:
    call = ctypes.WinDLL("kernel32").GetLogicalProcessorInformationEx  # type: ignore[attr-defined]

    def fetch(relation: int) -> bytes:
        size = ctypes.c_uint32(0)
        call(relation, None, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not call(relation, buf, ctypes.byref(size)):
            raise OSError("GetLogicalProcessorInformationEx failed")
        return buf.raw[: size.value]

    return parse_topology(fetch(0), fetch(2))


def topology() -> Topology:
    """This machine's cores, read once. Without core types (not Windows, or a failed call) all cores are equal."""
    with _lock:
        known = _state.get("topology")
    if known is not None:
        return known
    logical = os.cpu_count() or 1
    try:
        topo = _windows_topology() if sys.platform == "win32" else None
    except (OSError, AttributeError, ValueError, IndexError):
        _log.debug("core types unknown", exc_info=True)
        topo = None
    # More than 64 logical CPUs span processor groups, which the parser does not read.
    if topo is None or topo.performance < 1 or logical > 64:
        physical = psutil.cpu_count(logical=False) or logical
        topo = Topology(performance=physical, smt=max(0, logical - physical), efficient=0, low_power=0)
    with _lock:
        _state["topology"] = topo
    return topo
