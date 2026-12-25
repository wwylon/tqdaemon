"""Steering: the operator's level per project (first, boost, throttle, idle, hold) on top of task priorities.

- ``first`` and ``idle`` are ranks before / after every other project; ``boost`` and ``throttle`` add points.
- ``first`` / ``boost`` can set "tasks at once", which replaces the project's own ``max_tasks`` for new starts.
  ``throttle`` allows one task at a time. Computer, set, CPU, RAM and VRAM limits always stay.
- ``hold`` is the existing freeze flag; a row with level ``hold`` only remembers when it ends.

A level never stops a running task: after a boost ends, ``keep_tasks`` keeps the stop-the-excess check
(``scheduler._enforce_excess_running``) from stopping what the boost let start, until enough of them finished.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

LEVELS = ("first", "boost", "normal", "throttle", "idle", "hold")
LIFTED = ("first", "boost")
POINTS = {"boost": 30.0, "throttle": -30.0}
RANK = {"first": -1, "idle": 1}
MAX_TASKS_AT_ONCE = 64
#: Candidate rows all lifted projects may take together, so a boosted project with hundreds of tasks
#: that are held by its own limit never fills the admit window.
LIFTED_WINDOW = 64


class SteerError(ValueError):
    """The request was refused; the message is user-facing."""


@dataclass(frozen=True)
class Steer:
    level: str
    max_tasks: int = 0  # tasks at once while first / boost; 0 = the project's own limit
    keep_tasks: int = 0
    until_ts: float | None = None
    until_empty: bool = False
    set_by: str = ""
    set_at: float = 0.0

    def active(self, now: float) -> bool:
        return self.level != "normal" and not (self.until_ts is not None and self.until_ts <= now)


Steers = Mapping[str, Steer]


def load_all(conn: sqlite3.Connection) -> dict[str, Steer]:
    """Every stored row, also ended ones that still protect running tasks."""
    return {
        str(r["project"]): Steer(
            str(r["level"]),
            int(r["max_tasks"] or 0),
            int(r["keep_tasks"] or 0),
            r["until_ts"],
            bool(r["until_empty"]),
            str(r["set_by"] or ""),
            float(r["set_at"] or 0),
        )
        for r in conn.execute("SELECT * FROM project_steer").fetchall()
    }


def load(conn: sqlite3.Connection, now: float | None = None) -> dict[str, Steer]:
    """Levels that count now (``hold`` is the freeze flag and is not in here)."""
    now = time.time() if now is None else now
    return active_at(load_all(conn), now)


def active_at(steers: Steers, now: float) -> dict[str, Steer]:
    return {p: s for p, s in steers.items() if s.level != "hold" and s.active(now)}


def lifted(steers: Steers) -> list[str]:
    return sorted(p for p, s in steers.items() if s.level in LIFTED)


def apply_limits(limits: Mapping[str, Any] | None, s: Steer | None) -> dict[str, Any]:
    """A project's limits for *starting* a task, with its level applied. Never use this to stop tasks."""
    out = dict(limits or {})
    if s is None:
        return out
    own = float(out.get("max_tasks", 0) or 0)
    if s.level in LIFTED and s.max_tasks > 0 and own > 0:  # no own limit: "at once" must not add one
        out["max_tasks"] = float(s.max_tasks)
    elif s.level == "throttle":
        out["max_tasks"] = 1.0
    if s.level in ("throttle", "idle"):
        out["min_tasks"] = 0.0  # no slots are held back for a project the operator slowed down
    return out


def apply_all_limits(limits: Mapping[str, Mapping[str, Any]], steers: Steers) -> dict[str, dict[str, Any]]:
    return {p: apply_limits(limits.get(p), steers.get(p)) for p in {*limits, *steers}}


def keep_running(conn: sqlite3.Connection) -> dict[str, int]:
    """``{project: tasks}`` that a level let start: the stop-the-excess check leaves that many alone."""
    return {p: s.keep_tasks for p, s in load_all(conn).items() if s.keep_tasks > 0}


def capped_lifted(
    steers: Steers,
    limits_of: Callable[[str], Mapping[str, Any] | None],
    running_by_proj: Mapping[str, int],
    set_block: Callable[[str], Any] | None = None,
) -> set[str]:
    """Lifted projects that cannot start anything because of a task limit. They must not hold memory for later."""
    out = set()
    for p in lifted(steers):
        cap = int(apply_limits(limits_of(p), steers[p]).get("max_tasks", 0) or 0)
        if (cap > 0 and running_by_proj.get(p, 0) >= cap) or (set_block is not None and set_block(p)):
            out.add(p)
    return out


def not_lifted_sql(steers: Steers) -> tuple[str, str, list[Any], list[Any]]:
    """``(where, order_by, where_params, order_params)`` for the base window: lifted projects are read separately,
    lowered ones sort where the final order puts them. Without levels: no extra SQL at all."""
    up = lifted(steers)
    where = f" AND project NOT IN ({','.join('?' * len(up))})" if up else ""
    idle = [p for p, s in steers.items() if s.level == "idle"]
    slow = [p for p, s in steers.items() if s.level == "throttle"]
    order, params = "", []
    if idle:
        order += f"CASE WHEN project IN ({','.join('?' * len(idle))}) THEN 1 ELSE 0 END, "
        params += idle
    if slow:
        order += f"priority - CASE WHEN project IN ({','.join('?' * len(slow))}) THEN 30 ELSE 0 END DESC, "
        params += slow
    return where, order, list(up), params


def ends_later(steers: Steers, now: float, horizon: float) -> list[float]:
    """Times in ``(now, now + horizon]`` at which a level ends (the forecast sorts again there)."""
    ends = {s.until_ts for s in steers.values() if s.until_ts is not None and s.level != "hold"}
    return sorted(t for t in ends if now < t <= now + horizon)


def validate(level: str, *, max_tasks: int = 0, until_ts: float | None = None, until_empty: bool = False) -> None:
    if level not in LEVELS:
        raise SteerError(f"level must be one of {', '.join(LEVELS)}")
    if max_tasks and level not in LIFTED:
        raise SteerError("tasks at once can only be set with first or boost")
    if not 0 <= max_tasks <= MAX_TASKS_AT_ONCE:
        raise SteerError(f"tasks at once must be 1 to {MAX_TASKS_AT_ONCE}")
    if until_ts is not None and until_empty:
        raise SteerError("choose one end: a time or an empty queue")
    if until_ts is not None and until_ts <= time.time():
        raise SteerError("the end is in the past")
    if level == "hold" and until_empty:
        raise SteerError("a project on hold never empties its queue; choose a time")
    if level == "normal" and (until_ts is not None or until_empty):
        raise SteerError("normal has no end")


def change(old: Steer | None, level: str, *, max_tasks: int = 0, **kw: Any) -> Steer:
    """The row after a change; what earlier levels let start stays protected."""
    prev = max(old.keep_tasks, old.max_tasks if old.level in LIFTED else 0) if old else 0
    return Steer(level, max_tasks, max(prev, max_tasks), **kw)


def describe(c: Mapping[str, Any]) -> str:
    text = str(c["level"])
    if c.get("max_tasks"):
        text += f", {int(c['max_tasks'])} at once"
    if c.get("until_ts"):
        text += time.strftime(", until %Y-%m-%d %H:%M", time.localtime(float(c["until_ts"])))
    elif c.get("until_empty"):
        text += ", until its queue is empty"
    return text
