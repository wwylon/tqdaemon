"""What held the GPU back during a run: power limit, power draw, clock and the time the driver slowed the clock.

A card can report 100 % utilisation and still do half the work, because its power limit was lowered (laptop power
mode, weak charger) or it is hot. The driver counts the time per reason since it was loaded. A run gets the
difference between its start and its end. The counters belong to the whole card, so two runs that share it both get
the full time, and reasons can overlap: their sum may exceed the running time.

NVML only: without it (or on a remote worker) nothing is recorded.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from tqdaemon import resources

# name in the API -> NVML field; the counters are in nanoseconds
REASONS = {
    "sw_power_cap": "NVML_FI_DEV_CLOCKS_EVENT_REASON_SW_POWER_CAP",
    "sw_thermal": "NVML_FI_DEV_CLOCKS_EVENT_REASON_SW_THERM_SLOWDOWN",
    "hw_thermal": "NVML_FI_DEV_CLOCKS_EVENT_REASON_HW_THERM_SLOWDOWN",
    "hw_power_brake": "NVML_FI_DEV_CLOCKS_EVENT_REASON_HW_POWER_BRAKE_SLOWDOWN",
}
RUN_FIELDS = ("throttled_sec", "avg_power_w", "power_limit_w", "power_default_w")
SAMPLE_FIELDS = ("power_w", "power_limit_w", "gpu_clock_mhz")
LOW_LIMIT = 0.9  # a limit below this share of the default counts as lowered
_SLACK_SEC = 5.0


@dataclass(frozen=True)
class CardReading:
    index: int
    util_pct: float | None = None
    power_w: float | None = None
    limit_w: float | None = None
    default_w: float | None = None
    clock_mhz: float | None = None
    counters: dict[str, float] = field(default_factory=dict)  # seconds since the driver was loaded


def _errors(nv: Any) -> tuple[type[Exception], ...]:
    """What an NVML query raises: its own error, or a missing function / odd value with an old binding or driver."""
    return (getattr(nv, "NVMLError", RuntimeError), RuntimeError, AttributeError, TypeError, ValueError, OSError)


def shared_cards() -> list[CardReading]:
    """``read_cards``, at most once a second for all runs."""
    return resources.shared_gpu_probe("power", read_cards)


def read_cards() -> list[CardReading]:
    """One reading per card; empty without NVML. A value the card does not support is None (never 0)."""
    nv = resources._nvml()
    if nv is None:
        return []
    errors = _errors(nv)

    def ask(query: Any) -> float | None:
        try:
            return float(query())
        except errors:  # every query is optional on some board, driver or binding
            return None

    def watts(name: str, handle: Any) -> float | None:
        mw = ask(lambda: getattr(nv, name)(handle))
        return None if mw is None else round(mw / 1000.0, 1)

    out: list[CardReading] = []
    try:
        for i in range(nv.nvmlDeviceGetCount()):
            h = nv.nvmlDeviceGetHandleByIndex(i)
            out.append(
                CardReading(
                    index=i,
                    util_pct=ask(lambda h=h: nv.nvmlDeviceGetUtilizationRates(h).gpu),
                    power_w=watts("nvmlDeviceGetPowerUsage", h),
                    limit_w=watts("nvmlDeviceGetEnforcedPowerLimit", h),
                    default_w=watts("nvmlDeviceGetPowerManagementDefaultLimit", h),
                    clock_mhz=ask(lambda h=h: nv.nvmlDeviceGetClockInfo(h, nv.NVML_CLOCK_GRAPHICS)),
                    counters=_counters(nv, h),
                )
            )
    except errors:  # driver reset or card lost: no reading this time
        return []
    return out


def _counters(nv: Any, handle: Any) -> dict[str, float]:
    try:
        ids = {getattr(nv, const): name for name, const in REASONS.items() if hasattr(nv, const)}
        values = nv.nvmlDeviceGetFieldValues(handle, list(ids)) if ids else []
        return {ids[v.fieldId]: int(v.value.ullVal) / 1e9 for v in values if v.nvmlReturn == 0 and v.fieldId in ids}
    except _errors(nv):  # older drivers do not have the counters
        return {}


class RunPower:
    """Collects the readings of one run. ``dumps`` goes to ``runs.gpu_power_json`` so a restarted daemon continues."""

    def __init__(self, saved: str | None = None) -> None:
        self._lock = threading.Lock()  # written by the sampler thread, read by web requests
        self.cards: dict[str, dict[str, Any]] = {}
        self.latest: dict[int, CardReading] = {}
        try:
            data = json.loads(saved) if saved else {}
            if isinstance(data, dict) and isinstance(data.get("cards"), dict):
                self.cards = data["cards"]
        except ValueError:
            pass

    def note(self, cards: list[CardReading], *, using: bool, now: float | None = None) -> None:
        """Add a reading. ``using``: the run holds GPU memory now, so power and limit describe its work."""
        now = time.time() if now is None else now
        with self._lock:
            self._note(cards, using, now)

    def _note(self, cards: list[CardReading], using: bool, now: float) -> None:
        for c in cards:
            self.latest[c.index] = c
            s = self.cards.setdefault(str(c.index), {"util": 0.0, "n": 0, "power": 0.0, "power_n": 0, "low": 0})
            self._add_counters(s, c, now)
            if c.limit_w is not None:
                s["limit"] = min(c.limit_w, s.get("limit", c.limit_w))
            if c.default_w is not None:
                s["default"] = c.default_w
            if not using:
                continue
            s["n"] += 1
            s["util"] += c.util_pct or 0.0
            s["low"] += bool(c.limit_w and c.default_w and c.limit_w < LOW_LIMIT * c.default_w)
            if c.power_w is not None:
                s["power"] += c.power_w
                s["power_n"] += 1

    @staticmethod
    def _add_counters(s: dict[str, Any], c: CardReading, now: float) -> None:
        last, at = s.get("last") or {}, s.get("at", now)
        total = s.setdefault("throttled", {})
        for name, value in c.counters.items():
            if name in last:
                delta = value - last[name]
                # Lower: the driver was reloaded. More than the time that passed: not a real reading.
                total[name] = total.get(name, 0.0) + (delta if 0 <= delta <= now - at + _SLACK_SEC else 0.0)
            else:
                total.setdefault(name, 0.0)
        if c.counters:
            s["last"], s["at"] = c.counters, now

    def _main(self) -> tuple[int, dict[str, Any]] | None:
        """The card the run used: the busiest one while it held GPU memory."""
        if not self.cards:
            return None
        index = max(self.cards, key=lambda k: (self.cards[k].get("util", 0.0), -int(k)))
        return int(index), self.cards[index]

    def sample(self) -> tuple[float | None, float | None, float | None]:
        """Power, power limit and clock of the latest reading (``SAMPLE_FIELDS``)."""
        main = self._main()
        c = self.latest.get(main[0]) if main else None
        return (c.power_w, c.limit_w, c.clock_mhz) if c else (None, None, None)

    def lowered_limit(self) -> tuple[float, float] | None:
        """(limit, default) in W when the limit was below the default in most samples, else None."""
        main = self._main()
        if main is None or main[1]["n"] < 3 or main[1]["low"] * 2 <= main[1]["n"]:
            return None
        return main[1]["limit"], main[1]["default"]

    def dumps(self) -> str | None:
        with self._lock:
            return json.dumps({"cards": self.cards}) if self.cards else None


def run_fields(saved: str | None) -> dict[str, Any]:
    """The public fields of a run (``RUN_FIELDS``) from ``runs.gpu_power_json``; None where nothing was recorded."""
    out: dict[str, Any] = dict.fromkeys(RUN_FIELDS)
    main = RunPower(saved)._main()
    if main is None:
        return out
    s = main[1]
    if s.get("throttled"):
        out["throttled_sec"] = {k: round(v, 1) for k, v in s["throttled"].items()}
    if s.get("power_n"):
        out["avg_power_w"] = round(s["power"] / s["power_n"], 1)
    out["power_limit_w"], out["power_default_w"] = s.get("limit"), s.get("default")
    return out


def describe(fields: dict[str, Any]) -> str:
    """One line for the CLI, empty when nothing was recorded."""
    parts = []
    if fields.get("avg_power_w") is not None:
        parts.append(f"avg {fields['avg_power_w']:g} W")
    limit, default = fields.get("power_limit_w"), fields.get("power_default_w")
    if limit is not None:
        low = default and limit < LOW_LIMIT * default
        parts.append(f"limit {limit:g} W" + (f" (default {default:g} W)" if low else ""))
    slowed = {k: v for k, v in (fields.get("throttled_sec") or {}).items() if v >= 1}
    if slowed:
        parts.append("slowed down: " + ", ".join(f"{k} {v:.0f}s" for k, v in slowed.items()))
    return ", ".join(parts)
