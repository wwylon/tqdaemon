"""`tq why`: explain why a task is (not) running, from what the scheduler recorded plus a dry run.

The authoritative answer is the scheduler's last decision (``tasks.block_reason`` /
``last_error_code``, written each tick). The dry run (``plan.build_plan``) adds where the
task sits in the queue right now; it approximates one tick (see plan.py).
"""

from __future__ import annotations

import sqlite3
from typing import Any

from tqdaemon.preempt import candidates as preempt_candidates

_TERMINAL = ("completed", "failed", "interrupted", "cancelled")


def explain_task(conn: sqlite3.Connection, project: str, task_id: str, *, system: dict | None = None) -> dict[str, Any]:
    from tqdaemon.db import blocked_projects, failed_attempt_count, get_task, unmet_dependency_label
    from tqdaemon.plan import build_plan
    from tqdaemon.rows import row_get

    row = get_task(conn, project, task_id)
    if row is None:
        return {"ok": False, "error": f"task not found: {project}/{task_id}"}
    status = str(row["status"])
    out: dict[str, Any] = {
        "ok": True,
        "project": project,
        "task_id": task_id,
        "status": status,
        "enabled": bool(row_get(row, "enabled", 1)),
        "block_reason": row_get(row, "block_reason"),
        "last_error_code": row_get(row, "last_error_code"),
        "reasons": [],
    }
    reasons: list[str] = out["reasons"]
    if status == "running":
        reasons.append("it is running")
        # resource_history.cpu_pct / runs.peak_cpu_pct are already in "cores" units
        # (ActiveRun stores psutil cpu_percent sum / host logical count).
        run = conn.execute(
            "SELECT peak_cpu_pct FROM runs WHERE run_id = "
            "(SELECT last_run_id FROM tasks WHERE project = ? AND task_id = ?)",
            (project, task_id),
        ).fetchone()
        measured = float(run["peak_cpu_pct"]) if run is not None and run["peak_cpu_pct"] is not None else None
        if measured is None:
            sample = conn.execute(
                "SELECT cpu_pct FROM resource_history WHERE run_id = "
                "(SELECT last_run_id FROM tasks WHERE project = ? AND task_id = ?) "
                "ORDER BY ts DESC LIMIT 1",
                (project, task_id),
            ).fetchone()
            if sample is not None and sample["cpu_pct"] is not None:
                measured = float(sample["cpu_pct"])
        if measured is not None:
            out["measured_cpu_cores"] = round(measured, 2)
        from tqdaemon.rows import row_resources

        declared = float(row_resources(row).get("cpu_cores", 0) or 0)
        if declared > 0:
            out["plan"] = {"need": {"cpu_cores": declared}}
        return out
    if not out["enabled"]:
        reasons.append("disabled (enabled: false) — enable it to queue it")
    # Owner-facing stop / interrupt summary (human reason or TqDaemon auto-stop).
    if status in ("stopped", "interrupted", "suspended", "failed") or status in _TERMINAL:
        from tqdaemon.stop_summary import attach_stop_fields

        stop_info = attach_stop_fields(conn, project, task_id, row)
        out.update({k: v for k, v in stop_info.items() if v is not None})
        if stop_info.get("stop_summary"):
            reasons.append(stop_info["stop_summary"])
    if status in _TERMINAL and not any(str(r).startswith("stopped by") for r in reasons):
        reasons.append(f"finished ({status}) — retry it to run again")
    if status in ("suspended", "stopped") and not any(str(r).startswith("stopped by") for r in reasons):
        reasons.append(f"{status} — it is re-queued when resources allow, or retry it")
    if project in set(blocked_projects(conn)):
        reasons.append("project is paused or frozen")
    dep = unmet_dependency_label(conn, project, task_id)
    if dep:
        reasons.append(f"waiting on dependency {dep}")
    max_a = int(row_get(row, "max_attempts", 0) or 0)
    if max_a > 0:
        n = failed_attempt_count(conn, project, task_id)
        out["attempts"] = {"failed": n, "max": max_a}
        if n >= max_a:
            reasons.append(f"max_attempts reached ({n}/{max_a})")
    if out["block_reason"]:
        reasons.append(f"scheduler: {out['block_reason']}")
    _add_preempt_reason(conn, project, task_id, out, reasons)
    if status in ("queued", "stopped"):
        from tqdaemon.estimate import explain_ram_hint
        from tqdaemon.rows import row_resources

        out["ram_hint"] = explain_ram_hint(conn, project, task_id, row_resources(row))
    if status == "queued":
        plan = build_plan(conn, system=system, limit=200)
        if plan.get("measured_cpu_cores") is not None:
            out["host_cpu_used_cores"] = plan["measured_cpu_cores"]
        entry = next((e for e in plan["tasks"] if e["project"] == project and e["task_id"] == task_id), None)
        if entry is None:
            out["plan"] = {"verdict": "outside window", "reason": "more than 200 tasks ahead in the queue"}
        else:
            out["plan"] = {
                k: entry[k] for k in ("verdict", "reason", "start_order", "need", "free", "score_text") if k in entry
            }
            # Wave G: dry-run charges declared resources only — mark approximate.
            out["plan"]["approximate"] = True
            if entry["verdict"] == "start" and not reasons:
                reasons.append(
                    "nothing blocks it in the approximate dry-run "
                    "(declared resources only; estimate/antiflap/services may still hold it)"
                )
            elif entry["verdict"] == "blocked" and entry.get("reason") and not out["block_reason"]:
                reasons.append(f"dry run: {entry['reason']}")
    if not reasons:
        reasons.append("no blocking condition found")
    return out


def _add_preempt_reason(
    conn: sqlite3.Connection, project: str, task_id: str, out: dict[str, Any], reasons: list[str]
) -> None:
    """A waiting task that could pause a preemptible run (phase 1: the daemon only logs it)."""
    if out["status"] not in ("queued", "stopped"):
        return
    try:
        pair = next((p for p in preempt_candidates(conn) if p.contender == f"{project}/{task_id}"), None)
    except sqlite3.Error:
        return
    if pair is not None:
        out["would_preempt"] = pair.victim
        reasons.append(f"could pause preemptible {pair.victim} (dry run only; preemption is not switched on yet)")


def format_explanation(info: dict[str, Any]) -> str:
    if not info.get("ok"):
        return str(info.get("error"))
    lines = [f"{info['project']}/{info['task_id']}: {info['status']}"]
    lines += [f"  - {r}" for r in info["reasons"]]
    plan = info.get("plan")
    if plan and plan.get("verdict") is not None and not any(str(r).startswith("dry run") for r in info["reasons"]):
        extra = f" #{plan['start_order']}" if plan.get("start_order") else ""
        lines.append(f"  dry run: {plan['verdict']}{extra}" + (f" ({plan['reason']})" if plan.get("reason") else ""))
    if plan and plan.get("score_text"):
        lines.append(f"  queue order: {plan['score_text']}")
    if plan and plan.get("need") and plan.get("free"):
        lines.append("  " + format_need_free(plan["need"], plan["free"]))
    elif plan and plan.get("need") and info.get("measured_cpu_cores") is not None:
        need_cpu = float(plan["need"].get("cpu_cores") or 0)
        if need_cpu > 0:
            lines.append(f"  measured CPU {info['measured_cpu_cores']:g} cores (declared {need_cpu:g})")
    hint = info.get("ram_hint")
    if hint:
        lines.append(
            f"  RAM hint {hint['ram_gib']:.1f} GiB from {hint['source']}"
            + (f" (ignored outlier {hint['dropped_outlier']:.1f} GiB)" if hint.get("dropped_outlier") else "")
            + f" — wrong? tq hint reset {info['project']}/{info['task_id']}"
        )
    return "\n".join(lines)


_RESOURCE_LABELS = (("cpu_cores", "CPU", "cores"), ("ram_gib", "RAM", "GiB"), ("gpu_vram_gib", "VRAM", "GiB"))


def format_need_free(need: dict[str, float], free: dict[str, float]) -> str:
    """``needs CPU 1 cores (7 free) · RAM 20 GiB (10 free)`` — skips resources the task does not use."""
    parts = [
        f"{label} {need[key]:g} {unit} ({free.get(key, 0):g} free)"
        for key, label, unit in _RESOURCE_LABELS
        if float(need.get(key) or 0) > 0
    ]
    return "needs " + " · ".join(parts) if parts else "needs no declared resources"
