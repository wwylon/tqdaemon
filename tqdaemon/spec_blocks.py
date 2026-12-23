"""YAML specs that the directory scan must not (re-)register on its own.

``tq remove`` deletes the row but the YAML usually stays in the queue folder, so the next full scan (a daemon
restart, a cleared parse cache) registered it again and ran it; upgraded databases did the same with a backlog of
files that had failed to sync. Two reasons block a file, keyed by its content hash:

* ``removed``: the operator removed the task;
* ``stale``: first seen from a file nobody touched for ``STALE_SPEC_SEC`` and the task is ``non_idempotent``.

Editing the file lifts the block (new content, new intent), and so does an explicit ``tq add`` / submit.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from pathlib import Path

from tqdaemon._time import _now

STALE_SPEC_SEC = 24 * 3600.0


def spec_sha(path: str | Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def block(conn: sqlite3.Connection, project: str, task_id: str, sha: str, reason: str) -> None:
    """Record a block; the caller commits."""
    conn.execute(
        "INSERT OR REPLACE INTO spec_blocks (project, task_id, spec_sha, reason, blocked_at) VALUES (?,?,?,?,?)",
        (project, task_id, sha, reason, _now()),
    )


def unblock(conn: sqlite3.Connection, project: str, task_id: str) -> None:
    """Forget a block (explicit add / submit, or an edited file); the caller commits."""
    conn.execute("DELETE FROM spec_blocks WHERE project = ? AND task_id = ?", (project, task_id))


def check_new_task(
    conn: sqlite3.Connection,
    project: str,
    task_id: str,
    yaml_path: Path,
    *,
    enabled: bool,
    semantics: str,
    now: float | None = None,
) -> tuple[str, bool] | None:
    """For a task the scan has no row for: ``None`` to register it, else ``(reason, first_time)`` to skip it."""
    sha = spec_sha(yaml_path)
    row = conn.execute(
        "SELECT spec_sha, reason FROM spec_blocks WHERE project = ? AND task_id = ?", (project, task_id)
    ).fetchone()
    if row is not None:
        if row[0] == sha:
            return str(row[1]), False
        unblock(conn, project, task_id)
        return None
    if not enabled or semantics not in ("non_idempotent", "at_most_once") or not sha:
        return None
    try:
        age = (time.time() if now is None else now) - yaml_path.stat().st_mtime
    except OSError:
        return None
    if age <= STALE_SPEC_SEC:
        return None
    block(conn, project, task_id, sha, "stale")
    return "stale", True


def list_blocks(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    return [
        (str(r[0]), str(r[1]), str(r[2]))
        for r in conn.execute("SELECT project, task_id, reason FROM spec_blocks ORDER BY project, task_id")
    ]
