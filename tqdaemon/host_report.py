"""``tq report host``: when the computer is full, throttled or unused, and what running more at once costs.

Reads ``host_samples`` (one row a minute, :mod:`tqdaemon.host_signals`) and the finished runs. Nothing here changes
scheduling; it is the evidence for choosing ``max_running_tasks``, ``cpu_capacity_mode`` and the host limits.
"""

from __future__ import annotations

import re
import sqlite3
import statistics
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime
from typing import Any

from tqdaemon.host_signals import BUSY_PCT, Topology, best_speed

AWAY_SEC = 300.0  # no input for this long = away
SLOW_SPEED_PCT = 80.0
COMMIT_HIGH_PCT = 90.0
_MIN_RUN_SEC = 180.0
_MIN_FAMILY = 5  # runs of similar tasks needed before "slower than usual" means anything
_MIN_BUCKET_MINUTES = 60
_BUCKET_CORES = 4
_KNEE_SHARE = 0.95

Run = tuple[float, float, float, float | None]  # start, end, declared cores, speed against its own median


def _share(part: int, whole: int) -> float | None:
    return round(100.0 * part / whole, 1) if whole else None


def _is_away(row: Any) -> bool | None:
    if row["user_idle_sec"] is None and row["locked"] is None:
        return None
    return bool(row["locked"]) or (row["user_idle_sec"] or 0.0) >= AWAY_SEC


def presence(rows: list[Any]) -> dict[str, Any]:
    """Share of minutes with somebody at the computer, by local hour, and by weekday and hour."""
    hours: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    grid: dict[tuple[int, int], list[int]] = defaultdict(lambda: [0, 0])
    for r in rows:
        away = _is_away(r)
        if away is None:
            continue
        at = datetime.fromtimestamp(r["ts"])
        for cell in (hours[at.hour], grid[(at.weekday(), at.hour)]):
            cell[0] += not away
            cell[1] += 1
    return {
        "known_minutes": sum(c[1] for c in hours.values()),
        "present_pct_by_hour": {h: _share(*hours[h]) for h in sorted(hours)},
        "present_pct_by_weekday_hour": {f"{d}-{h:02d}": _share(*grid[(d, h)]) for d, h in sorted(grid)},
    }


def _finished_runs(conn: sqlite3.Connection, since: float) -> list[Run]:
    """Local completed runs of 3+ minutes, with their speed against the median of similar tasks."""
    found = conn.execute(
        "SELECT r.project, r.task_id, unixepoch(r.started_at) AS a, unixepoch(r.finished_at) AS b, "
        "COALESCE(json_extract(t.resources, '$.cpu_cores'), 1) AS cores "
        "FROM runs r JOIN tasks t ON t.project = r.project AND t.task_id = r.task_id "
        "WHERE r.status = 'completed' AND r.worker_id IS NULL AND unixepoch(r.finished_at) >= ? "
        "AND unixepoch(r.finished_at) - unixepoch(r.started_at) >= ?",
        (since, _MIN_RUN_SEC),
    ).fetchall()
    family: dict[tuple[str, str], list[float]] = defaultdict(list)
    for r in found:
        family[(r["project"], re.sub(r"\d+", "#", r["task_id"]))].append(r["b"] - r["a"])
    out: list[Run] = []
    for r in found:
        durations = family[(r["project"], re.sub(r"\d+", "#", r["task_id"]))]
        speed = statistics.median(durations) / (r["b"] - r["a"]) if len(durations) >= _MIN_FAMILY else None
        out.append((r["a"], r["b"], float(r["cores"] or 0), speed))
    return sorted(out, key=lambda run: run[0])


def slowdown(runs: list[Run]) -> list[dict[str, Any]]:
    """How long tasks take against their own median, by the declared cores running next to them."""
    starts = [r[0] for r in runs]
    buckets: dict[int, list[float]] = defaultdict(list)
    for i, (a, b, _cores, speed) in enumerate(runs):
        if not speed:
            continue
        others = sum(
            cores * max(0.0, min(b, b2) - max(a, a2))
            for j, (a2, b2, cores, _) in enumerate(runs[: bisect_left(starts, b)])
            if j != i and b2 > a
        ) / (b - a)
        buckets[int(others // _BUCKET_CORES)].append(1.0 / speed)
    return [
        {
            "other_cores": f"{k * _BUCKET_CORES}-{(k + 1) * _BUCKET_CORES}",
            "runs": len(v),
            "relative_duration": round(statistics.median(v), 2),
        }
        for k, v in sorted(buckets.items())
        if len(v) >= _MIN_FAMILY
    ]


def throughput(rows: list[Any], runs: list[Run]) -> dict[str, Any]:
    """Work done per minute (declared cores x speed) by how many declared cores ran, and where it stops growing.

    A minute counts only when at least half of its declared cores belong to runs with a known speed.
    """
    buckets: dict[int, list[float]] = defaultdict(list)
    active: list[Run] = []
    nxt = 0
    for r in rows:
        ts, declared = r["ts"], float(r["declared_cores"] or 0)
        while nxt < len(runs) and runs[nxt][0] <= ts:
            active.append(runs[nxt])
            nxt += 1
        active = [run for run in active if run[1] > ts]
        known = [(cores, speed) for _a, _b, cores, speed in active if speed]
        weight = sum(c for c, _ in known)
        if declared <= 0 or weight < declared / 2:
            continue
        buckets[int(declared // _BUCKET_CORES)].append(declared * sum(c * s for c, s in known) / weight)
    table = [
        {
            "declared_cores": f"{k * _BUCKET_CORES}-{(k + 1) * _BUCKET_CORES}",
            "minutes": len(v),
            "work": round(statistics.mean(v), 1),
        }
        for k, v in sorted(buckets.items())
        if len(v) >= _MIN_BUCKET_MINUTES
    ]
    knee = None
    if len(table) >= 3:
        best = max(b["work"] for b in table)
        first = next(b for b in table if b["work"] >= _KNEE_SHARE * best)
        if first is not table[-1]:  # still growing at the most seen so far: no knee yet
            knee = first["declared_cores"]
    return {"by_declared_cores": table, "stops_growing_at": knee}


def build_host_report(conn: sqlite3.Connection, topo: Topology, *, days: int = 14, now: float) -> dict[str, Any]:
    since = now - max(1, days) * 86400.0
    rows = conn.execute("SELECT * FROM host_samples WHERE ts >= ? ORDER BY ts", (since,)).fetchall()
    busy = [r for r in rows if (r["cpu_pct"] or 0) >= BUSY_PCT]
    best = best_speed(r["cpu_perf_pct"] for r in busy if r["cpu_perf_pct"] is not None)
    slow = [
        r for r in busy if best and r["cpu_perf_pct"] is not None and r["cpu_perf_pct"] < best * SLOW_SPEED_PCT / 100
    ]
    commit = [r["commit_pct"] for r in rows if r["commit_pct"] is not None]
    power = [r["cpu_power_w"] for r in busy if r["cpu_power_w"] is not None]
    runs = _finished_runs(conn, since)
    return {
        "days": days,
        "minutes": len(rows),
        "cores": topo.describe(),
        "capacity": topo.capacity(),
        "cpu_full_pct": _share(len(busy), len(rows)),
        "cpu_full_by_other_programs_pct": _share(sum(1 for r in busy if not r["running_tasks"]), len(busy)),
        "cpu_slow_pct_of_full": _share(len(slow), len(busy)) if best else None,
        "cpu_power_w_when_full": round(statistics.median(power), 1) if power else None,
        "commit_max_pct": max(commit, default=None),
        "commit_high_minutes": sum(1 for c in commit if c >= COMMIT_HIGH_PCT),
        "over_capacity_pct": _share(sum(1 for r in rows if (r["declared_cores"] or 0) > topo.capacity()), len(rows)),
        "presence": presence(rows),
        "slowdown": slowdown(runs),
        "throughput": throughput(rows, runs),
    }


def _hours(by_hour: dict[int, float | None], wanted: Any) -> str:
    return ", ".join(f"{h:02d}" for h, pct in by_hour.items() if pct is not None and wanted(pct)) or "none"


def format_host_report(rep: dict[str, Any]) -> list[str]:
    def pct(value: float | None) -> str:
        return "not known" if value is None else f"{value:g}%"

    lines = [
        f"host report: {rep['days']} days, {rep['minutes']} minutes recorded",
        f"cpu:         {rep['cores']}",
    ]
    if not rep["minutes"]:
        return [*lines, "No samples yet: the daemon writes one a minute (it needs version 0.20 or later)."]
    watts = rep["cpu_power_w_when_full"]
    slow = rep["cpu_slow_pct_of_full"]
    slowed = (
        "not known yet (needs 30 minutes with a full CPU)"
        if slow is None
        else f"{slow:g}% of the full time ran below {SLOW_SPEED_PCT:g}% of the best speed"
    )
    lines += [
        f"cpu full:    {pct(rep['cpu_full_pct'])} of the time"
        + (f", at {watts:g} W" if watts is not None else "")
        + f"; {pct(rep['cpu_full_by_other_programs_pct'])} of that with no tq task running",
        f"slowed down: {slowed}",
        f"commit:      highest {pct(rep['commit_max_pct'])}, {rep['commit_high_minutes']} minutes at "
        f"{COMMIT_HIGH_PCT:g}% or more (Windows refuses memory at 100%)",
        f"declared:    more cores than the {rep['capacity']:g} real ones {pct(rep['over_capacity_pct'])} of the time "
        "(cpu_capacity_mode=weighted would have held tasks then)",
    ]
    by_hour = rep["presence"]["present_pct_by_hour"]
    if by_hour:
        lines.append(f"at the computer: usually (over 50%) in hours {_hours(by_hour, lambda p: p > 50)}")
        lines.append(f"away:            almost always (under 10%) in hours {_hours(by_hour, lambda p: p < 10)}")
    if rep["slowdown"]:
        lines.append("time a task takes against its usual, by the declared cores running next to it:")
        lines += [
            f"  {b['other_cores']:>7} cores  x{b['relative_duration']:.2f}  ({b['runs']} runs)" for b in rep["slowdown"]
        ]
    table = rep["throughput"]["by_declared_cores"]
    if table:
        lines.append("work done per minute, by the declared cores running (estimated from finished runs):")
        lines += [f"  {b['declared_cores']:>7} cores  {b['work']:>5.1f}  ({b['minutes']} minutes)" for b in table]
    knee = rep["throughput"]["stops_growing_at"]
    lines.append(
        f"More than {knee} declared cores at once brings no more work."
        if knee
        else "Where more tasks at once stop helping is not known yet: too few minutes, or still growing."
    )
    return lines
