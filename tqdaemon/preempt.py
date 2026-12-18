"""Priority preemption of ``preemptible`` runs: who may pause whom (plan/priority_preemption.md).

:func:`candidates` finds the pairs. With config ``preempt_enabled=0`` (the default) the daemon only logs them once
(``would preempt``) and ``tq why`` shows them; with ``preempt_enabled=1`` it suspends the victim (stop reason
``priority_preempt`` → ``stopped`` / ``tq.stop.preempt``, restarted with ``resume_args``). A running task V may be
paused for a queued task C when:

- V declared ``preemptible: true`` (``tasks.preempt``), runs on the local daemon, is not ``exclusive``, and has
  run at least its ``min_runtime_sec``;
- ``C.priority >= V.priority + V.min_priority_gap``;
- V was paused fewer than ``max_per_day`` times since local midnight;
- C is waiting only on capacity (``tq.block.resources``); when that block is a project cap (``project …``), V
  belongs to the same project;
- V's exit would make room for C (:func:`frees_enough`): a slot cap is freed by any run; a CPU / RAM / VRAM block
  needs V to hold at least C's declared amount of each resource the block names (conservative).

Among several victims for one C, the lowest priority goes first, then the most recent checkpoint (least work lost),
then the shortest run so far. Each victim is offered to one contender per pass.
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from tqdaemon import errors as tqerr
from tqdaemon._time import parse_iso
from tqdaemon.jsonutil import parse_json_obj
from tqdaemon.rows import row_resources

_RESOURCE_WORDS = {
    "cpu_cores": ("cpu", "cpu_cores", "cores"),
    "ram_gib": ("ram", "ram_gib", "memory"),
    "gpu_vram_gib": ("vram", "gpu", "gpu_vram_gib"),
}
_SLOT_WORDS = ("max_tasks", "max_running", "max_concurrent", "slot")


def frees_enough(block_reason: str, need: dict[str, Any], held: dict[str, Any]) -> bool:
    """Would the victim's exit (it holds ``held``) unblock a task that needs ``need`` and is blocked by this?"""
    text = block_reason.lower()
    if any(w in text for w in _SLOT_WORDS):
        return True
    found = set(re.findall(r"[a-z_]+", text))  # whole words: "vram" must not also read as "ram"
    named = [k for k, words in _RESOURCE_WORDS.items() if found.intersection(words)]
    for key in named or list(_RESOURCE_WORDS):
        want = float(need.get(key) or 0)
        if want > 0 and float(held.get(key) or 0) < want:
            return False
    return True


def _midnight_utc_iso(now: float) -> str:
    lt = time.localtime(now)
    midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(midnight))


def preempted_today(conn: sqlite3.Connection, project: str, task_id: str, *, now: float | None = None) -> int:
    """How many runs of the task ended ``tq.stop.preempt`` since local midnight."""
    since = _midnight_utc_iso(time.time() if now is None else now)
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE project = ? AND task_id = ? AND last_error_code = ? AND started_at >= ?",
        (project, task_id, tqerr.STOP_PREEMPT, since),
    ).fetchone()
    return int(row["n"] or 0)


@dataclass(frozen=True)
class Pair:
    contender: str  # project/task_id of the waiting task
    contender_priority: int
    victim: str  # project/task_id of the running preemptible task
    victim_priority: int
    victim_run_id: int
    elapsed_sec: float
    checkpoint_age_sec: float | None  # None when the run never reported a checkpoint
    mode: str = "suspend"  # the victim's preempt_mode

    def describe(self) -> str:
        ckpt = (
            f"last checkpoint {self.checkpoint_age_sec / 60:.0f} min ago"
            if self.checkpoint_age_sec is not None
            else "no checkpoint reported"
        )
        return (
            f"{self.contender} (priority {self.contender_priority}) could pause {self.victim} "
            f"(priority {self.victim_priority}, running {self.elapsed_sec / 60:.0f} min, {ckpt})"
        )


UNCLEAN_LIMIT = 2  # unclean preempt exits within UNCLEAN_WINDOW_SEC that make a task non-preemptible
UNCLEAN_WINDOW_SEC = 7 * 86400


def unclean_preempts(conn: sqlite3.Connection, project: str, task_id: str, *, now: float | None = None) -> int:
    """Pauses in the last week that did not end in a cooperative exit 75 (the task ignored the request or crashed).

    ``UNCLEAN_LIMIT`` of them make :func:`candidates` skip the task: its checkpoint cannot be trusted. The project
    hears it through ``advice.not_restartable``; fixing the script and waiting out the week clears it.
    """
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime((time.time() if now is None else now) - UNCLEAN_WINDOW_SEC))
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM runs WHERE project = ? AND task_id = ? AND stop_reason = 'priority_preempt'"
        " AND status != 'running' AND COALESCE(exit_code, -1) != 75 AND started_at >= ?",
        (project, task_id, since),
    ).fetchone()
    return int(row["n"] or 0)


def _victims(conn: sqlite3.Connection, now: float) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT t.project, t.task_id, t.priority, t.preempt, t.resources, r.run_id, r.started_at, r.metrics_json"
        " FROM tasks t JOIN runs r ON r.run_id = t.last_run_id"
        " WHERE t.status = 'running' AND r.status = 'running' AND COALESCE(t.preempt, '{}') != '{}'"
        " AND t.exclusive = 0 AND r.worker_id IS NULL AND t.stop_requested = 0"
    ).fetchall()
    out = []
    for r in rows:
        knobs = parse_json_obj(r["preempt"])
        try:
            elapsed = now - parse_iso(r["started_at"]).timestamp()
        except (TypeError, ValueError):
            continue
        if elapsed < float(knobs.get("min_runtime_sec", 600)):
            continue
        if preempted_today(conn, r["project"], r["task_id"], now=now) >= int(knobs.get("max_per_day", 3)):
            continue
        if unclean_preempts(conn, r["project"], r["task_id"], now=now) >= UNCLEAN_LIMIT:
            continue
        ckpt = parse_json_obj(r["metrics_json"]).get("_checkpoint_at")
        out.append(
            {
                "key": f"{r['project']}/{r['task_id']}",
                "project": r["project"],
                "priority": int(r["priority"]),
                "gap": int(knobs.get("min_priority_gap", 10)),
                "run_id": int(r["run_id"]),
                "elapsed": elapsed,
                "ckpt_age": (now - float(ckpt)) if isinstance(ckpt, (int, float)) else None,
                "held": row_resources(r),
                "mode": str(knobs.get("mode") or "suspend"),
            }
        )
    # Cheapest to pause first: lowest priority, freshest checkpoint, shortest run.
    out.sort(key=lambda v: (v["priority"], v["ckpt_age"] if v["ckpt_age"] is not None else float("inf"), v["elapsed"]))
    return out


def candidates(conn: sqlite3.Connection, *, now: float | None = None) -> list[Pair]:
    """Every (contender, victim) pair the preempt rules allow right now; read only."""
    t = time.time() if now is None else now
    victims = _victims(conn, t)
    if not victims:
        return []
    contenders = conn.execute(
        "SELECT project, task_id, priority, resources, COALESCE(block_reason, '') AS block_reason FROM tasks"
        " WHERE status IN ('queued', 'stopped') AND enabled = 1 AND last_error_code = ?"
        " ORDER BY priority DESC, enqueued_at",
        (tqerr.BLOCK_RESOURCES,),
    ).fetchall()
    pairs: list[Pair] = []
    taken: set[str] = set()
    for c in contenders:
        own_cap = str(c["block_reason"]).startswith("project ")
        for v in victims:
            if v["key"] in taken or int(c["priority"]) < v["priority"] + v["gap"]:
                continue
            if own_cap and v["project"] != c["project"]:
                continue
            if not frees_enough(str(c["block_reason"]), row_resources(c), v["held"]):
                continue
            taken.add(v["key"])
            pairs.append(
                Pair(
                    contender=f"{c['project']}/{c['task_id']}",
                    contender_priority=int(c["priority"]),
                    victim=v["key"],
                    victim_priority=v["priority"],
                    victim_run_id=v["run_id"],
                    elapsed_sec=v["elapsed"],
                    checkpoint_age_sec=v["ckpt_age"],
                    mode=v["mode"],
                )
            )
            break
    return pairs


def log_dry_run(conn: sqlite3.Connection, seen: set[tuple[str, int]], *, now: float | None = None) -> list[str]:
    """Phase 1: the ``would preempt`` lines not logged yet for this (contender, victim run). Never raises."""
    try:
        pairs = candidates(conn, now=now)
    except sqlite3.Error:
        return []
    lines = []
    for p in pairs:
        key = (p.contender, p.victim_run_id)
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"would preempt (dry run): {p.describe()}")
    if len(seen) > 5000:  # a long-lived daemon: forget old pairs, they cannot repeat (run ids grow)
        seen.clear()
    return lines
