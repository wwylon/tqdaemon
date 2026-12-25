"""Changing and ending project levels (see :mod:`tqdaemon.steer` for what a level does)."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from tqdaemon.db import clear_config_cache, is_project_frozen, set_project_frozen
from tqdaemon.operator_features import write_audit
from tqdaemon.steer import LIFTED, Steer, SteerError, change, describe, load_all, validate


def has_waiting(conn: sqlite3.Connection, project: str) -> bool:
    sql = "SELECT 1 FROM tasks WHERE project = ? AND status IN ('queued', 'stopped') AND enabled = 1 LIMIT 1"
    return conn.execute(sql, (project,)).fetchone() is not None


def _store(conn: sqlite3.Connection, project: str, s: Steer) -> None:
    if s.level == "normal" and not s.keep_tasks:
        conn.execute("DELETE FROM project_steer WHERE project = ?", (project,))
        return
    conn.execute(
        "INSERT OR REPLACE INTO project_steer (project, level, max_tasks, keep_tasks, until_ts, until_empty, "
        "set_by, set_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (project, s.level, s.max_tasks, s.keep_tasks, s.until_ts, int(s.until_empty), s.set_by, s.set_at),
    )


def set_levels(
    conn: sqlite3.Connection,
    changes: Iterable[Mapping[str, Any]],
    *,
    actor: str,
    keep_frozen: Collection[str] = (),
) -> None:
    """Apply ``[{project, level, max_tasks?, until_ts?, until_empty?}]``: all or nothing, each one in the audit log.

    A level other than hold unfreezes the project, except those in ``keep_frozen``."""
    rows = list(changes)
    for c in rows:
        opts = {"until_ts": c.get("until_ts"), "until_empty": bool(c.get("until_empty"))}
        validate(str(c["level"]), max_tasks=int(c.get("max_tasks") or 0), **opts)
        if opts["until_empty"] and not has_waiting(conn, str(c["project"])):
            raise SteerError(f"{c['project']} has nothing waiting, so this would end at once")
    now = time.time()
    old = load_all(conn)
    conn.commit()
    with conn:
        for c in rows:
            _store(
                conn,
                str(c["project"]),
                change(
                    old.get(str(c["project"])),
                    str(c["level"]),
                    max_tasks=int(c.get("max_tasks") or 0),
                    until_ts=c.get("until_ts"),
                    until_empty=bool(c.get("until_empty")),
                    set_by=actor,
                    set_at=now,
                ),
            )
    for c in rows:
        project, level = str(c["project"]), str(c["level"])
        hold = level == "hold"
        if is_project_frozen(conn, project) != hold and (hold or project not in keep_frozen):
            set_project_frozen(conn, project, hold, keep_steer=True)
        write_audit(conn, actor, "project_steer", project, project, describe(c))


def clear(conn: sqlite3.Connection, projects: Collection[str] | None = None, *, actor: str) -> list[str]:
    """Back to normal: every steered project (or the given ones). Projects frozen elsewhere stay frozen."""
    rows = {p: s for p, s in load_all(conn).items() if s.level != "normal" and (projects is None or p in projects)}
    by_hand = [p for p, s in rows.items() if s.level != "hold"]
    set_levels(conn, [{"project": p, "level": "normal"} for p in rows], actor=actor, keep_frozen=by_hand)
    return sorted(rows)


def sweep(conn: sqlite3.Connection, now: float | None = None) -> list[str]:
    """Once per scheduler tick: end levels that are due and forget protected tasks that finished.
    Returns the projects that went back to normal."""
    rows = load_all(conn)
    if not rows:
        return []
    now = time.time() if now is None else now
    running = {
        str(r[0]): int(r[1])
        for r in conn.execute("SELECT project, COUNT(*) FROM tasks WHERE status = 'running' GROUP BY project")
    }
    ended: list[str] = []
    changed = False
    for p, s in rows.items():
        level = s.level
        if level == "hold" and not is_project_frozen(conn, p):
            level = "normal"  # unfrozen by hand meanwhile
        elif level != "normal" and (not s.active(now) or (s.until_empty and not has_waiting(conn, p))):
            ended.append(p)
            level = "normal"
        up = s.max_tasks if level in LIFTED else 0
        keep = max(up, min(max(s.keep_tasks, s.max_tasks if s.level in LIFTED else 0), running.get(p, 0)))
        if level == s.level and keep == s.keep_tasks and not (level == "normal" and keep == 0):
            continue
        n = up if level == "normal" else s.max_tasks
        _store(conn, p, Steer(level, n, keep, s.until_ts, s.until_empty, s.set_by, s.set_at))
        changed = True
    if changed:
        conn.commit()
    for p in ended:
        if rows[p].level == "hold":
            set_project_frozen(conn, p, False, keep_steer=True)
        write_audit(conn, "tqdaemon", "project_steer", p, p, f"{rows[p].level} ended")
    if ended:
        clear_config_cache()
    return ended
