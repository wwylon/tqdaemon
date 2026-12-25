"""CPU, GPU and running time the Timeline's tasks will probably need, per project.

Average cores and GPU share of a task come from its own past runs, else from runs with a similar name, else from how
the project's runs compare with what they declare, else from the declaration. Advisory: nothing is scheduled by it.
"""

from __future__ import annotations

import os
import re
import sqlite3
import statistics
import time
from collections import defaultdict
from datetime import datetime
from typing import Any

from tqdaemon.usage_report import build_usage_report

_HISTORY_DAYS = 60
_MIN_RUN_SEC = 30
_PER_KEY = 20  # newest runs per task or family
_LOAD_POINTS = 96
_GUESSED_DURATION = frozenset({"project_avg", "global_avg", "unknown"})
_KEEP_DAYS = 60
RECORD_HOURS = 24
_COMPARED = ("run_hours", "cpu_hours", "gpu_hours")

Usage = tuple[float, float]  # average cores, share of the time the GPU was busy (0..1)


def _family(task_id: str) -> str:
    return re.sub(r"\d+", "#", task_id)


def _median(pairs: list[Usage]) -> Usage:
    return statistics.median(p[0] for p in pairs), statistics.median(p[1] for p in pairs)


def build_usage_index(conn: sqlite3.Connection) -> dict[str, Any]:
    """Medians of what finished local runs measured: per task, per family of names, and per project."""
    own: dict[tuple[str, str], list[Usage]] = defaultdict(list)
    family: dict[tuple[str, str], list[Usage]] = defaultdict(list)
    ratio: dict[str, list[float]] = defaultdict(list)
    gpu: dict[str, list[float]] = defaultdict(list)
    for r in conn.execute(
        "SELECT r.project, r.task_id, r.cpu_seconds, COALESCE(r.gpu_busy_seconds, 0) AS gpu_s, r.peak_vram_gib, "
        "unixepoch(r.finished_at) - unixepoch(r.started_at) AS sec, "
        "COALESCE(json_extract(t.resources, '$.cpu_cores'), 1) AS declared "
        "FROM runs r LEFT JOIN tasks t ON t.project = r.project AND t.task_id = r.task_id "
        "WHERE r.cpu_seconds > 0 AND r.worker_id IS NULL AND r.finished_at >= datetime('now', ?) "
        "ORDER BY r.run_id DESC",
        (f"-{_HISTORY_DAYS} days",),
    ):
        if not r["sec"] or r["sec"] < _MIN_RUN_SEC:
            continue
        used = (r["cpu_seconds"] / r["sec"], min(1.0, r["gpu_s"] / r["sec"]))
        for table, key in ((own, r["task_id"]), (family, _family(r["task_id"]))):
            if len(table[(r["project"], key)]) < _PER_KEY:
                table[(r["project"], key)].append(used)
        if r["declared"] > 0:
            ratio[r["project"]].append(used[0] / float(r["declared"]))
        if (r["peak_vram_gib"] or 0) > 0.1:
            gpu[r["project"]].append(used[1])
    return {
        "own": {k: _median(v) for k, v in own.items()},
        "family": {k: _median(v) for k, v in family.items()},
        "ratio": {k: statistics.median(v) for k, v in ratio.items() if len(v) >= 3},
        "gpu": {k: statistics.median(v) for k, v in gpu.items()},
        "threads": os.cpu_count() or 1,
    }


def predict_usage(index: dict[str, Any], project: str, task_id: str, declared: float, vram: float) -> tuple[Usage, str]:
    """((average cores, GPU share), source); source: history | similar | project | declared."""
    hit, source = index["own"].get((project, task_id)), "history"
    if hit is None:
        hit, source = index["family"].get((project, _family(task_id))), "similar"
    if hit is None:
        ratio = index["ratio"].get(project)
        share = index["gpu"].get(project, 1.0) if vram > 0 else 0.0
        hit, source = (declared * (ratio or 1.0), share), "project" if ratio else "declared"
    return (min(float(index["threads"]), hit[0]), hit[1]), source


def _load(bars: list[dict[str, Any]], span: float, threads: int) -> dict[str, Any]:
    """Average cores in use and GPU share in equal steps over the window."""
    step = max(60.0, span / _LOAD_POINTS)
    n = max(1, int(span / step + 0.999))
    cores, gpu = [0.0] * n, [0.0] * n
    for b in bars:
        i = int(b["start_sec"] / step)
        while i < n and i * step < b["end_sec"]:
            part = (min(b["end_sec"], (i + 1) * step) - max(b["start_sec"], i * step)) / step
            cores[i] += b["cores"] * part
            gpu[i] += b["gpu_share"] * part
            i += 1
    return {
        "step_sec": step,
        "threads": threads,
        "cores": [round(min(float(threads), c), 2) for c in cores],
        "gpu": [round(min(1.0, g), 3) for g in gpu],
    }


def add_usage(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    """Give every bar its predicted usage and the forecast a table per project and a load curve."""
    index = build_usage_index(conn)
    table: dict[str, dict[str, Any]] = {}
    for b in data["bars"]:
        (cores, share), source = predict_usage(index, b["project"], b["task_id"], b.pop("cpu_declared"), b["vram_gib"])
        hours = (b["end_sec"] - b["start_sec"]) / 3600.0
        b |= {"cores": round(cores, 2), "gpu_share": round(share, 3), "usage_source": source}
        b |= {"cpu_hours": round(cores * hours, 3), "gpu_hours": round(share * hours, 3)}
        row = table.setdefault(
            b["project"],
            {"project": b["project"], "tasks": 0, "run_hours": 0.0, "cpu_hours": 0.0, "gpu_hours": 0.0, "_guess": 0.0},
        )
        row["tasks"] += 1
        row["run_hours"] += hours
        row["cpu_hours"] += cores * hours
        row["gpu_hours"] += share * hours
        row["_guess"] += hours if source == "declared" or b["estimate_source"] in _GUESSED_DURATION else 0.0
        row["end_at"] = max(row.get("end_at", ""), b["end_at"])
        row["beyond_window"] = row.get("beyond_window", False) or b["clipped"]
    rows = sorted(table.values(), key=lambda r: -r["cpu_hours"])
    for row in rows:
        row["uncertain"] = row.pop("_guess") > row["run_hours"] / 2
        row |= {k: round(row[k], 2) for k in ("run_hours", "cpu_hours", "gpu_hours")}
    threads = index["threads"]
    data["usage"] = {
        "projects": rows,
        "totals": {k: round(sum(r[k] for r in rows), 2) for k in ("tasks", "run_hours", "cpu_hours", "gpu_hours")},
        "not_included": len(data["not_shown"]),
    }
    data["load"] = _load(data["bars"], float(data["span_sec"]), threads)
    return data


def format_usage_forecast(data: dict[str, Any]) -> list[str]:
    usage = data["usage"]
    lines = [
        f"expected in the next {data['hours']} h",
        f"{'project':<24}{'tasks':>6}{'time h':>9}{'CPU h':>9}{'GPU busy h':>12}  done",
    ]
    for r in usage["projects"]:
        done = "later" if r["beyond_window"] else f"{datetime.fromisoformat(r['end_at']).astimezone():%a %H:%M}"
        name = ("~" if r["uncertain"] else "") + r["project"]
        lines.append(
            f"{name[:23]:<24}{r['tasks']:>6}{r['run_hours']:>9.1f}{r['cpu_hours']:>9.1f}{r['gpu_hours']:>12.1f}  {done}"
        )
    t = usage["totals"]
    lines.append(f"{'total':<24}{t['tasks']:>6}{t['run_hours']:>9.1f}{t['cpu_hours']:>9.1f}{t['gpu_hours']:>12.1f}")
    if any(r["uncertain"] for r in usage["projects"]):
        lines.append("~ mostly guessed: these tasks have no similar finished runs.")
    if usage["not_included"]:
        lines.append(f"{usage['not_included']} queued tasks are not included (paused, blocked or starting later).")
    return lines


def record_if_due(conn: sqlite3.Connection, now: float | None = None) -> bool:
    """Once a day, keep the 24 h forecast to compare it later with what happened."""
    from tqdaemon.timeline_forecast import forecast_timeline

    now = time.time() if now is None else now
    last = conn.execute("SELECT MAX(ts) FROM usage_forecast").fetchone()[0]
    if last is not None and now - last < 86400:
        return False
    usage = forecast_timeline(conn, hours=RECORD_HOURS)["usage"]
    rows = [*usage["projects"], {"project": "", **usage["totals"]}]  # '' = total, also when nothing is planned
    conn.executemany(
        "INSERT OR REPLACE INTO usage_forecast (ts, project, hours, run_seconds, cpu_seconds, gpu_seconds) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (int(now), r["project"], RECORD_HOURS, r["run_hours"] * 3600, r["cpu_hours"] * 3600, r["gpu_hours"] * 3600)
            for r in rows
        ],
    )
    conn.execute("DELETE FROM usage_forecast WHERE ts < ?", (int(now) - _KEEP_DAYS * 86400,))
    conn.commit()
    return True


def compared_days(conn: sqlite3.Connection, *, days: int = 14, now: float | None = None) -> list[dict[str, Any]]:
    """Every recorded forecast that has come true: ``{ts, predicted: {project: hours}, actual: {project: hours}}``."""
    now = time.time() if now is None else now
    out = []
    for s in conn.execute(
        "SELECT DISTINCT ts, hours FROM usage_forecast WHERE ts >= ? AND ts + hours * 3600 <= ? ORDER BY ts",
        (int(now - days * 86400), int(now)),
    ).fetchall():
        predicted = {
            f["project"]: {
                k: f[col] / 3600.0
                for k, col in zip(_COMPARED, ("run_seconds", "cpu_seconds", "gpu_seconds"), strict=True)
            }
            for f in conn.execute("SELECT * FROM usage_forecast WHERE ts = ? AND project != ''", (s["ts"],))
        }
        actual = {
            a["project"]: {
                k: a[col] or 0.0 for k, col in zip(_COMPARED, ("run_hours", "cpu_hours", "gpu_busy_hours"), strict=True)
            }
            for a in build_usage_report(conn, s["ts"], s["ts"] + s["hours"] * 3600, now=now)["summary"]
        }
        out.append({"ts": s["ts"], "predicted": predicted, "actual": actual})
    return out


def build_accuracy(conn: sqlite3.Connection, *, days: int = 14, now: float | None = None) -> list[dict[str, Any]]:
    """Predicted and actual hours per project over the recorded days that are complete."""
    compared = compared_days(conn, days=days, now=now)
    out: dict[str, dict[str, Any]] = {}
    for day in compared:
        for kind in ("predicted", "actual"):
            for name, hours in day[kind].items():
                row = out.setdefault(
                    name, {"project": name, **{f"{p}_{k}": 0.0 for p in ("predicted", "actual") for k in _COMPARED}}
                )
                for k, v in hours.items():
                    row[f"{kind}_{k}"] += v
    rows = [{k: round(v, 2) if isinstance(v, float) else v for k, v in r.items()} for r in out.values()]
    for r in rows:
        r["days"] = len(compared)
    return sorted(rows, key=lambda r: -r["actual_cpu_hours"])


def format_accuracy(rows: list[dict[str, Any]]) -> list[str]:
    if not rows:
        return ["No forecast to compare yet: the daemon keeps one a day, and each needs 24 hours to come true."]
    lines = [
        f"forecast and what happened, {rows[0]['days']} day(s); tasks added after the forecast only count as actual",
        f"{'project':<24}{'time h':>16}{'CPU h':>16}{'GPU busy h':>16}   (predicted / actual)",
    ]
    for r in rows:
        cells = (f"{r['predicted_' + k]:.1f} / {r['actual_' + k]:.1f}" for k in ("run_hours", "cpu_hours", "gpu_hours"))
        lines.append(f"{r['project'][:23]:<24}" + "".join(f"{c:>16}" for c in cells))
    return lines
