"""What each project used in a period: CPU core-hours, GPU hours and running time.

CPU and GPU-busy time come from ``usage_snapshot`` (hourly, kept 400 days), running time and GPU-task time from
``runs``, cut at the edges of the period; runs deleted with their task are made up from the snapshot. Read-only.
"""

from __future__ import annotations

import os
import sqlite3
import time
from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

_HOUR = 3600
_FIRST_DAY = date(2000, 1, 1)  # nothing is older, and Windows cannot convert local times near 1970
_DAILY_FROM_DAYS = 14  # longer periods are drawn in days, not hours
_GPU_MIN_GIB = 0.1
_VRAM_MAX_GIB = 1024.0  # more than this on average for an hour is a broken sample (seen once: 9.5 million)
_GONE_MIN_H = 1 / 60  # a smaller difference is sampling noise
_LOST = frozenset({"failed", "stopped", "interrupted"})
_FIELDS = ("cpu_hours", "gpu_busy_hours", "vram_gib_hours", "run_hours", "gpu_run_hours", "lost_hours", "remote_hours")


def _day_start(d: date) -> float:
    d = max(d, _FIRST_DAY)
    return datetime(d.year, d.month, d.day).timestamp()  # local midnight, also on daylight-saving days


def parse_period(
    *, days: int | None = None, first: str | None = None, last: str | None = None, now: float | None = None
) -> tuple[float, float]:
    """(start, end) in epoch seconds. ``first``/``last`` are local dates (YYYY-MM-DD), both included."""
    now = time.time() if now is None else now
    if not first and not last:
        return now - max(1, days or 7) * 86400.0, now
    today = datetime.fromtimestamp(now).date()
    a = date.fromisoformat(first) if first else None
    b = min(date.fromisoformat(last), max(today, a or today)) if last else today
    a = a or b
    if b < a:
        raise ValueError("the first day is after the last day")
    if a > today:
        raise ValueError("the period is in the future")
    return _day_start(a), min(now, _day_start(b + timedelta(days=1)))


def _overlap(a: float, b: float, start: float, end: float) -> float:
    return max(0.0, min(b, end) - max(a, start))


def _bucket_edges(start: float, end: float) -> list[float]:
    """Start of every bucket of the period: clock hours, or local days for long periods."""
    if end - start > _DAILY_FROM_DAYS * 86400:
        day, edges = datetime.fromtimestamp(start).date(), []
        while _day_start(day) < end:
            edges.append(_day_start(day))
            day += timedelta(days=1)
        return edges
    first = int(start) // _HOUR * _HOUR
    return [float(t) for t in range(first, int(end) + (int(end) < end), _HOUR)]


def _add_measured(
    conn: sqlite3.Connection, start: float, end: float, project: str | None, now: float, threads: int, add: Any
) -> tuple[set[str], list[tuple[int, str, float, float]]]:
    """CPU, GPU-busy and VRAM time per hour. Returns the projects whose CPU had to be cut to what is possible, and
    the recorded (hour, project, running, GPU-task) seconds of the hours that are wholly inside the period."""
    rows = conn.execute(
        "SELECT ts, project, SUM(cpu_seconds) AS cpu, SUM(gpu_seconds) AS vram, SUM(gpu_busy_seconds) AS busy, "
        "SUM(run_seconds) AS run, SUM(gpu_run_seconds) AS gpu_run "
        "FROM usage_snapshot WHERE ts > ? AND ts < ? GROUP BY ts, project ORDER BY ts",
        (start - _HOUR, end),
    ).fetchall()
    per_hour: dict[int, float] = defaultdict(float)
    for r in rows:
        per_hour[r["ts"]] += r["cpu"]
    cut: dict[str, float] = defaultdict(float)
    total: dict[str, float] = defaultdict(float)
    recorded: list[tuple[int, str, float, float]] = []
    for r in rows:
        if project and r["project"] != project:
            continue
        ts = r["ts"]
        # An hour at the edge of the period counts in proportion; the running hour is only as long as it has lasted.
        part = _overlap(ts, ts + _HOUR, start, end) / max(1.0, min(ts + _HOUR, now) - ts)
        fits = min(1.0, threads * _HOUR / per_hour[ts]) if per_hour[ts] else 1.0  # counted twice before schema 50
        cpu = r["cpu"] * min(1.0, part)
        total[r["project"]] += cpu
        cut[r["project"]] += cpu * (1.0 - fits)
        add(ts, r["project"], "cpu_hours", cpu * fits)
        if r["vram"] <= _VRAM_MAX_GIB * _HOUR:
            add(ts, r["project"], "vram_gib_hours", r["vram"] * min(1.0, part))
        if r["busy"] is not None:
            add(ts, r["project"], "gpu_busy_hours", r["busy"] * min(1.0, part))
        if r["run"] and part > 0.999:
            recorded.append((ts, r["project"], r["run"], r["gpu_run"] or 0.0))
    return {p for p, lost in cut.items() if lost > 0.01 * total[p]}, recorded


def _add_runs(
    conn: sqlite3.Connection, start: float, end: float, project: str | None, now: float, edges: list[float], add: Any
) -> dict[str, int]:
    """Running time per bucket; returns the number of runs per project."""
    counts: dict[str, int] = defaultdict(int)
    where, args = ("AND project = ?", [project]) if project else ("", [])
    for r in conn.execute(
        "SELECT project, status, worker_id, peak_vram_gib, unixepoch(started_at) AS a, "  # noqa: S608
        "COALESCE(unixepoch(finished_at), CASE WHEN status = 'running' THEN ? END) AS b FROM runs "
        "WHERE unixepoch(started_at) < ? AND COALESCE(unixepoch(finished_at), ?) > ? " + where,
        [now, end, now, start, *args],
    ):
        if r["a"] is None or r["b"] is None or _overlap(r["a"], r["b"], start, end) <= 0:
            continue
        counts[r["project"]] += 1
        fields = ["run_hours"]
        if (r["peak_vram_gib"] or 0) > _GPU_MIN_GIB:
            fields.append("gpu_run_hours")
        if r["status"] in _LOST:
            fields.append("lost_hours")
        if r["worker_id"]:
            fields.append("remote_hours")
        for i in range(max(0, bisect_right(edges, r["a"]) - 1), len(edges)):
            edge = edges[i]
            if edge >= r["b"]:
                break
            nxt = edges[i + 1] if i + 1 < len(edges) else end
            sec = _overlap(max(r["a"], start), min(r["b"], end), edge, nxt)
            for name in fields if sec > 0 else ():
                add(edge, r["project"], name, sec)
    return counts


def build_usage_report(
    conn: sqlite3.Connection,
    start: float,
    end: float,
    *,
    project: str | None = None,
    now: float | None = None,
    threads: int | None = None,
) -> dict[str, Any]:
    """Per project (most CPU first), in total, and as a series of hours or days."""
    now = time.time() if now is None else now
    threads = threads or os.cpu_count() or 1
    start = max(start, _day_start(_FIRST_DAY))
    edges = _bucket_edges(start, end)
    sums: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    series: dict[str, dict[float, dict[str, float]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))

    def add(ts: float, name: str, field: str, seconds: float) -> None:
        sums[name][field] += seconds / _HOUR
        series[name][_bucket_of(edges, ts)][field] += seconds / _HOUR

    approx, recorded = _add_measured(conn, start, end, project, now, threads, add)
    counts = _add_runs(conn, start, end, project, now, edges, add)
    kept: dict[tuple[str, float], list[float]] = defaultdict(lambda: [0.0, 0.0])
    for ts, name, run_s, gpu_s in recorded:
        hours = kept[(name, _bucket_of(edges, ts))]
        hours[0] += run_s / _HOUR
        hours[1] += gpu_s / _HOUR
    for (name, bucket), hours in kept.items():  # what the hourly records have and the runs table no longer has
        for field, recorded_h in zip(("run_hours", "gpu_run_hours"), hours, strict=True):
            gone = recorded_h - series[name][bucket].get(field, 0.0)
            if gone > _GONE_MIN_H:
                add(bucket, name, field, gone * _HOUR)
    span_h = max(1e-9, (end - start) / _HOUR)
    projects = []
    for name, got in sums.items():
        row: dict[str, Any] = {"project": name, "runs": counts.get(name, 0), "cpu_approx": name in approx}
        row |= {f: round(got.get(f, 0.0), 3) for f in _FIELDS}
        if "gpu_busy_hours" not in got:
            row["gpu_busy_hours"] = None
        if not row["runs"] and row["cpu_hours"]:  # its tasks were removed, and their runs with them: unknown, not 0
            row |= dict.fromkeys(("runs", "lost_hours"))
            row |= {f: row[f] or None for f in ("run_hours", "gpu_run_hours")}
        row["cpu_share_pct"] = round(100.0 * got.get("cpu_hours", 0.0) / (threads * span_h), 1)
        projects.append(row)
    projects.sort(key=lambda r: (-r["cpu_hours"], -(r["run_hours"] or 0.0), r["project"]))
    totals: dict[str, Any] = {f: round(sum(p[f] or 0.0 for p in projects), 3) for f in _FIELDS}
    totals["runs"] = sum(p["runs"] or 0 for p in projects)
    totals["cpu_share_pct"] = round(100.0 * totals["cpu_hours"] / (threads * span_h), 1)
    since = conn.execute("SELECT MIN(ts) FROM usage_snapshot WHERE gpu_busy_seconds IS NOT NULL").fetchone()[0]
    return {
        "from": int(start),
        "to": int(end),
        "threads": threads,
        "bucket": "day" if len(edges) > 1 and edges[1] - edges[0] > _HOUR else "hour",
        "gpu_busy_since": since if since is None or since > start else None,
        "summary": projects,
        "totals": totals,
        "by_project": {
            name: [{"ts": int(ts)} | {f: round(v.get(f, 0.0), 4) for f in _FIELDS} for ts, v in sorted(points.items())]
            for name, points in sorted(series.items())
        },
    }


def _bucket_of(edges: list[float], ts: float) -> float:
    return edges[max(0, bisect_right(edges, ts) - 1)] if edges else ts


def _h(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f}"


def format_usage_report(rep: dict[str, Any]) -> list[str]:
    def when(ts: int) -> str:
        return f"{datetime.fromtimestamp(ts):%Y-%m-%d %H:%M}"

    head = f"{'project':<24}{'CPU h':>10}{'share':>8}{'GPU task h':>12}{'GPU busy h':>12}{'time h':>9}{'failed h':>9}{'runs':>6}"
    lines = [f"usage {when(rep['from'])} to {when(rep['to'])}, computer: {rep['threads']} threads", head]
    for r in [*rep["summary"], {"project": "total", "cpu_approx": False, **rep["totals"]}]:
        cpu = ("~" if r["cpu_approx"] else "") + _h(r["cpu_hours"])
        lines.append(
            f"{r['project'][:23]:<24}{cpu:>10}{r['cpu_share_pct']:>7.1f}%{_h(r['gpu_run_hours']):>12}"
            f"{_h(r['gpu_busy_hours']):>12}{_h(r['run_hours']):>9}{_h(r['lost_hours']):>9}"
            f"{'-' if r['runs'] is None else r['runs']:>6}"
        )
    lines.append("CPU h = core-hours. failed h = time in failed, stopped or interrupted runs.")
    if any(r["runs"] is None for r in rep["summary"]):
        lines.append("- in runs: the tasks were removed since, and their runs with them.")
    if any(r["cpu_approx"] for r in rep["summary"]):
        lines.append("~ older hours counted some CPU time twice; they are cut to what the computer can do.")
    if rep["gpu_busy_since"]:
        lines.append(f"GPU busy time is recorded since {when(rep['gpu_busy_since'])}.")
    if rep["totals"]["remote_hours"]:
        lines.append(
            f"{_h(rep['totals']['remote_hours'])} h ran on other machines: their CPU and GPU are not measured."
        )
    return lines
