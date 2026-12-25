"""Every numeric ``TQ_METRIC`` value a run printed, thinned for a chart (GET /api/runs/<id>/series).

The database keeps only the last 60 values of 8 metrics; the log has all of them. Log lines carry no time, so times
before the stored ones are spread evenly from the start of the run (``time_estimated``).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from tqdaemon.db import get_config
from tqdaemon.dt_utils import parse_utc
from tqdaemon.logio import readable_log

MAX_LOG_BYTES = 32 * 1024 * 1024
MAX_POINTS = 1500
MAX_METRICS = 64
_PREFIX = b"TQ_METRIC "
_STEP_KEYS = ("step", "global_step", "iteration", "iter")


def _number(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return float(v)


def read_metric_lines(path: Path) -> tuple[list[dict[str, float]], bool]:
    """The numeric values of every TQ_METRIC line, and whether the log was too long to read whole."""
    rows = []
    with open(path, "rb") as fh:
        size = fh.seek(0, 2)
        fh.seek(max(0, size - MAX_LOG_BYTES))
        if size > MAX_LOG_BYTES:
            fh.readline()
        for line in fh:
            if not line.startswith(_PREFIX):
                continue
            try:
                got = json.loads(line[len(_PREFIX) :])
            except ValueError:
                continue
            if isinstance(got, dict):
                rows.append({str(k): n for k, v in got.items() if (n := _number(v)) is not None})
    return rows, size > MAX_LOG_BYTES


def _times(rows: list[dict[str, float]], stored: dict[str, list], start: float) -> tuple[list[float], bool]:
    """Seconds since the start for every line: known for the newest ones, even steps before them."""
    known: dict[int, float] = {}
    for key, pts in stored.items():
        at = [i for i, r in enumerate(rows) if key in r][-len(pts) :]
        for i, p in zip(at, pts[-len(at) :], strict=True):
            known[i] = max(0.0, float(p[0]) - start)
    first = min(known, default=None)
    if first is None:
        return [], False
    out, last = [], 0.0
    for i in range(len(rows)):
        if i < first:
            last = known[first] * (i + 1) / (first + 1)
        else:
            last = max(last, known.get(i, last))
        out.append(round(last, 1))
    return out, first > 0


def thin(values: list[float], limit: int = MAX_POINTS) -> list[int]:
    """Indexes to keep: the lowest and highest value of every stretch, so peaks survive."""
    n = len(values)
    if n <= limit:
        return list(range(n))
    parts = limit // 2
    keep = {0, n - 1}
    for b in range(parts):
        part = range(b * n // parts, (b + 1) * n // parts)
        keep |= {min(part, key=values.__getitem__), max(part, key=values.__getitem__)}
    return sorted(keep)


def _pack(rows: list[dict[str, float]], times: list[float]) -> dict[str, dict[str, list]]:
    """``{metric: {v, step?, epoch?, time?}}`` with the step and epoch last seen before each value."""
    names = list(dict.fromkeys(k for r in rows for k in r))[:MAX_METRICS]
    step_key = next((k for k in _STEP_KEYS if k in names), None)
    axes: dict[str, list[float | None]] = {}
    for axis, key in (("step", step_key), ("epoch", "epoch" if "epoch" in names else None)):
        if key is None:
            continue
        seen: float | None = None
        axes[axis] = [seen := r.get(key, seen) for r in rows]
    if times:
        axes["time"] = list(times)
    out = {}
    for name in names:
        at = [i for i, r in enumerate(rows) if name in r]
        at = [at[j] for j in thin([rows[i][name] for i in at])]
        out[name] = {"v": [rows[i][name] for i in at], "n": at, **{a: [col[i] for i in at] for a, col in axes.items()}}
    return out


def run_series(conn: sqlite3.Connection, run_id: int) -> dict[str, Any] | None:
    run = conn.execute(
        "SELECT run_id, project, task_id, status, started_at, log_path, metrics_json FROM runs WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    if run is None:
        return None
    try:
        kept = json.loads(run["metrics_json"] or "{}").get("_series") or {}
    except (ValueError, AttributeError):
        kept = {}
    begun = parse_utc(run["started_at"])
    start = begun.timestamp() if begun else 0.0
    rows: list[dict[str, float]] = []
    partial = False
    path = readable_log(run["log_path"]) if run["log_path"] else None
    if path is not None and path.exists():
        rows, partial = read_metric_lines(path)
        cap = int(get_config(conn).get("retention_log_max_bytes") or 0)
        partial = partial or (run["status"] != "running" and 0 < cap <= path.stat().st_size * 1.02)
    longest = max((len(p) for p in kept.values()), default=0)
    source = "log"
    if len(rows) < longest:  # the log is gone or was cut shorter than what the database kept
        source, partial = "stored", True
        by_time: dict[float, dict[str, float]] = {}
        for key, pts in kept.items():
            for ts, v in pts:
                by_time.setdefault(float(ts), {})[key] = float(v)
        rows = [by_time[ts] for ts in sorted(by_time)]
        times, estimated = [round(max(0.0, ts - start), 1) for ts in sorted(by_time)], False
    else:
        times, estimated = _times(rows, kept, start) if begun else ([], False)
    return {
        "run_id": run["run_id"],
        "project": run["project"],
        "task_id": run["task_id"],
        "status": run["status"],
        "started_at": run["started_at"],
        "source": source,
        "partial": partial,
        "time_estimated": estimated,
        "metrics": _pack(rows, times),
    }
