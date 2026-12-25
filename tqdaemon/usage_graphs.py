"""What the graphs of the Usage page need besides the report (GET /api/usage/graphs).

The period before for comparison, how busy each hour of the week is, the hours expected next, and forecasts next to
what happened. Read-only.
"""

from __future__ import annotations

import math
import os
import sqlite3
import statistics
import time
from collections import defaultdict
from datetime import datetime
from typing import Any

from tqdaemon.timeline_forecast import cached_forecast
from tqdaemon.usage_forecast import compared_days
from tqdaemon.usage_report import build_usage_report

_HOUR = 3600
_DAY = 86400
_WEEK_MIN_DAYS = 28  # a shorter period would leave most hours of the week with one sample or none
_COMPARED = ("cpu_hours", "gpu_run_hours", "run_hours")
_GPU_MIN_GIB = 0.1


def period_before(
    conn: sqlite3.Connection, start: float, end: float, project: str | None, now: float
) -> dict[str, Any] | None:
    """The same hours, whole days earlier; None when the records do not reach back that far."""
    # The margin covers a start cut to whole seconds and the 25-hour day in autumn.
    shift = max(1, math.ceil((end - start) / _DAY - 0.05)) * _DAY
    first = conn.execute("SELECT MIN(ts) FROM usage_snapshot").fetchone()[0]
    if first is None or first > start - shift + _HOUR:
        return None
    rep = build_usage_report(conn, start - shift, end - shift, project=project, now=now)
    return {
        "from": rep["from"],
        "to": rep["to"],
        "totals": {k: rep["totals"][k] for k in _COMPARED},
        "projects": {r["project"]: {k: r[k] for k in _COMPARED} for r in rep["summary"]},
    }


def busy_week(
    conn: sqlite3.Connection, start: float, end: float, project: str | None, threads: int | None = None
) -> dict[str, Any]:
    """Average use of the CPU and GPU in percent for every hour of the week, Monday first; None = no such hour."""
    threads = threads or os.cpu_count() or 1
    start = min(start, end - _WEEK_MIN_DAYS * _DAY)
    first = conn.execute("SELECT MIN(ts) FROM usage_snapshot").fetchone()[0]
    out: dict[str, Any] = {"from": int(max(start, first or end)), "to": int(end)}
    where, args = ("AND project = ?", [project]) if project else ("", [])
    got: dict[int, tuple[float, float | None]] = {
        r[0]: (r[1], r[2])
        for r in conn.execute(
            "SELECT ts, SUM(cpu_seconds), SUM(gpu_busy_seconds) FROM usage_snapshot "  # noqa: S608
            f"WHERE ts >= ? AND ts + 3600 <= ? {where} GROUP BY ts",
            [start, end, *args],
        )
    }
    gpu_from = conn.execute("SELECT MIN(ts) FROM usage_snapshot WHERE gpu_busy_seconds IS NOT NULL").fetchone()[0]
    cells: dict[str, dict[tuple[int, int], list[float]]] = {"cpu": defaultdict(list), "gpu": defaultdict(list)}
    hour = math.ceil(out["from"] / _HOUR) * _HOUR
    while hour + _HOUR <= end:
        at = datetime.fromtimestamp(hour)
        cpu, gpu = got.get(hour, (0.0, None))
        cells["cpu"][(at.weekday(), at.hour)].append(min(100.0, 100.0 * cpu / (threads * _HOUR)))
        if gpu_from is not None and hour >= gpu_from:
            cells["gpu"][(at.weekday(), at.hour)].append(min(100.0, 100.0 * (gpu or 0.0) / _HOUR))
        hour += _HOUR
    for name, by in cells.items():
        out[name] = [
            [round(statistics.fmean(by[(d, h)]), 1) if by.get((d, h)) else None for h in range(24)] for d in range(7)
        ]
    return out


def hours_ahead(forecast: dict[str, Any], project: str | None) -> dict[str, list[dict[str, float]]]:
    """Expected hours per project and clock hour, in the fields of the usage report."""
    t0 = datetime.fromisoformat(forecast["window_start"]).timestamp()
    span = float(forecast["span_sec"])
    out: dict[str, dict[int, dict[str, float]]] = defaultdict(
        lambda: defaultdict(lambda: dict.fromkeys(_COMPARED, 0.0))
    )
    for b in forecast["bars"]:
        if project and b["project"] != project:
            continue
        a, z = t0 + max(0.0, b["start_sec"]), t0 + min(span, b["end_sec"])
        hour = int(a) // _HOUR * _HOUR
        while hour < z:
            part = max(0.0, min(z, hour + _HOUR) - max(a, hour)) / _HOUR
            cell = out[b["project"]][hour]
            cell["run_hours"] += part
            cell["cpu_hours"] += part * b["cores"]
            cell["gpu_run_hours"] += part if (b["vram_gib"] or 0) > _GPU_MIN_GIB else 0.0
            hour += _HOUR
    return {
        name: [{"ts": ts} | {k: round(v, 4) for k, v in cell.items()} for ts, cell in sorted(hours.items())]
        for name, hours in sorted(out.items())
    }


def forecast_days(conn: sqlite3.Connection, project: str | None, now: float) -> list[dict[str, Any]]:
    """One row per day: predicted and actual hours in total, or of one project."""
    rows = []
    for day in compared_days(conn, now=now):
        row: dict[str, Any] = {"ts": day["ts"]}
        for kind in ("predicted", "actual"):
            hours = [v for name, v in day[kind].items() if not project or name == project]
            row[kind] = {k: round(sum(h[k] for h in hours), 2) for k in ("run_hours", "cpu_hours", "gpu_hours")}
        rows.append(row)
    return rows


def build_usage_graphs(
    conn: sqlite3.Connection, start: float, end: float, *, project: str | None = None, now: float | None = None
) -> dict[str, Any]:
    now = time.time() if now is None else now
    ahead = None
    if end >= now - _HOUR:  # the period ends now: go on with what is expected
        hours = 72 if end - start > 2 * _DAY else 24
        ahead = {"hours": hours, "by_project": hours_ahead(cached_forecast(conn, hours=hours), project)}
    return {
        "before": period_before(conn, start, end, project, now),
        "week": busy_week(conn, start, end, project),
        "ahead": ahead,
        "forecast_days": forecast_days(conn, project, now),
    }
