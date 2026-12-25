"""Automatic queue ordering: bounded bonuses and penalties added to each task's own priority.

Projects set priorities without seeing each other's queues. The scheduler adds small, tunable adjustments on top
(each bounded by its weight; a weight of 0 turns the factor off; all 0 gives plain priority order):

- ``nearly_done``: a task resumed after a stop gets ``w x`` the progress fraction of its last run.
- ``short``: ``w / (1 + T / ref)`` for the estimated time to finish ``T`` (unknown ``T`` counts as ``ref``).
- ``spread``: ``-w x`` running tasks of the same project (at most 2).
- ``cpu_share``: ``-w x`` the project's share of recent (decayed) CPU seconds across all projects.

The operator's level for a project (``steer``) comes on top: ``boost`` +30 and ``throttle`` -30 points; ``first`` and
``idle`` are ranks before and after everything else.

GPU first (``gpu_first``) still ranks above all of this; see ``resources.sort_queued_fairshare``.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from tqdaemon._db_tasks import bulk_prior_run_seconds
from tqdaemon.eta import _timing, remaining
from tqdaemon.resources import gpu_first_active, sort_queued_fairshare
from tqdaemon.rows import has_col
from tqdaemon.steer import POINTS, RANK, Steers
from tqdaemon.steer import load as load_steers

#: Config key -> default weight (priority points).
WEIGHTS: dict[str, float] = {
    "sched_w_nearly_done": 10.0,
    "sched_w_short": 10.0,
    "sched_w_spread": 5.0,
    "sched_w_cpu_share": 5.0,
}
SHORT_REF_KEY = "sched_short_ref_sec"
SHORT_REF_DEFAULT = 1800.0
SPREAD_CAP = 2
_RESUMED = ("stopped", "interrupted", "suspended")

Key = tuple[str, str]


def _weight(cfg: dict[str, Any], key: str) -> float:
    try:
        return max(0.0, float(cfg.get(key, WEIGHTS[key])))
    except (TypeError, ValueError):
        return WEIGHTS[key]


def _col(row: Any, name: str) -> Any:
    return row[name] if has_col(row, name) else None


def _last_runs(conn: sqlite3.Connection, queued: list[Any]) -> dict[Key, sqlite3.Row]:
    ids = {int(_col(r, "last_run_id")): (r["project"], r["task_id"]) for r in queued if _col(r, "last_run_id")}
    out: dict[Key, sqlite3.Row] = {}
    keys = list(ids)
    for i in range(0, len(keys), 900):
        part = keys[i : i + 900]
        sql = (
            "SELECT run_id, project, task_id, status, progress_pct, wall_sec, metrics_json FROM runs "  # noqa: S608
            f"WHERE run_id IN ({','.join('?' * len(part))})"
        )
        for run in conn.execute(sql, part):
            out[ids[int(run["run_id"])]] = run
    return out


def _cpu_share(conn: sqlite3.Connection) -> dict[str, float]:
    rows = conn.execute("SELECT project, cpu_seconds FROM project_usage").fetchall()
    total = sum(max(0.0, float(r["cpu_seconds"] or 0.0)) for r in rows)
    if total <= 0:
        return {}
    return {r["project"]: max(0.0, float(r["cpu_seconds"] or 0.0)) / total for r in rows}


def score_queued(
    conn: sqlite3.Connection, queued: list[Any], occ: dict[str, Any], cfg: dict[str, Any]
) -> dict[Key, dict[str, float]]:
    """Per-task breakdown ``{factor: points}`` (non-zero factors only)."""
    w_done, w_short = _weight(cfg, "sched_w_nearly_done"), _weight(cfg, "sched_w_short")
    w_spread, w_cpu = _weight(cfg, "sched_w_spread"), _weight(cfg, "sched_w_cpu_share")
    if not queued or not (w_done or w_short or w_spread or w_cpu):
        return {}
    try:
        ref = max(1.0, float(cfg.get(SHORT_REF_KEY, SHORT_REF_DEFAULT)))
    except (TypeError, ValueError):
        ref = SHORT_REF_DEFAULT
    last = _last_runs(conn, queued) if (w_done or w_short) else {}
    resumed = {k: run for k, run in last.items() if run["status"] in _RESUMED}
    prior = bulk_prior_run_seconds(conn, resumed) if (resumed and w_short) else {}
    share = _cpu_share(conn) if w_cpu else {}
    running = occ.get("n_running_by_proj") or {}
    out: dict[Key, dict[str, float]] = {}
    for row in queued:
        key = (row["project"], row["task_id"])
        parts: dict[str, float] = {}
        run = resumed.get(key)
        pct = run["progress_pct"] if run is not None else None
        if w_done and pct is not None:
            parts["nearly_done"] = w_done * min(1.0, max(0.0, float(pct) / 100.0))
        if w_short:
            predicted = _col(row, "predicted_duration_sec")
            left = None
            if run is not None:
                est = remaining(
                    progress_pct=pct,
                    timing=_timing(run["metrics_json"]),
                    elapsed_sec=run["wall_sec"] or 0.0,
                    predicted_sec=predicted,
                    prior_elapsed_sec=prior.get(key),
                )
                # A run already past its history estimate ("history" says 0 left) is not nearly done: unknown.
                left = est[0] if est and not (est[1] == "history" and est[0] <= 0) else None
            elif predicted and float(predicted) > 0:
                left = float(predicted)
            parts["short"] = w_short / (1.0 + (ref if left is None else max(0.0, left)) / ref)
        if w_spread and running.get(row["project"]):
            parts["spread"] = -w_spread * min(SPREAD_CAP, int(running[row["project"]]))
        if w_cpu and share.get(row["project"]):
            parts["cpu_share"] = -w_cpu * share[row["project"]]
        parts = {k: round(v, 1) for k, v in parts.items() if round(v, 1) != 0}
        if parts:
            out[key] = parts
    return out


def order_queued(
    conn: sqlite3.Connection,
    queued: list[Any],
    occ: dict[str, Any],
    cfg: dict[str, Any],
    steers: Steers | None = None,
) -> tuple[list[Any], dict[str, float], dict[Key, dict[str, float]]]:
    """Queue order the scheduler admits in: ``(sorted rows, gpu usage by project, score breakdown)``.

    One place for local admit, remote claim and ``tq plan``, so the dry run matches the scheduler.
    ``steers``: project levels to use (a what-if forecast); default: the stored ones.
    """
    usage = {
        r["project"]: float(r["gpu_seconds"] or 0.0)
        for r in conn.execute("SELECT project, gpu_seconds FROM project_usage").fetchall()
    }
    breakdown = score_queued(conn, queued, occ, cfg)
    steers = load_steers(conn) if steers is None else steers
    if steers:
        for row in queued:
            s = steers.get(row["project"])
            if s is not None and s.level in POINTS:
                breakdown.setdefault((row["project"], row["task_id"]), {})[s.level] = POINTS[s.level]
    ordered = sort_queued_fairshare(
        queued,
        dict(occ.get("gpu_running_by_proj") or {}),
        usage,
        float(cfg.get("fairshare_weight", 1e-6)),
        gpu_first=gpu_first_active(cfg, occ),
        bonus_by_key={k: sum(v.values()) for k, v in breakdown.items()},
        rank_by_proj={p: RANK[s.level] for p, s in steers.items() if s.level in RANK},
    )
    return ordered, usage, breakdown


def format_breakdown(priority: Any, parts: dict[str, float] | None) -> str:
    """``priority 50 +short 6.0 -spread 5.0`` for `tq why` / `tq plan`."""
    text = f"priority {priority}"
    for name, pts in (parts or {}).items():
        text += f" {'+' if pts >= 0 else '-'}{name} {abs(pts):g}"
    return text
