"""Content-addressed skip for idempotent tasks (C-033).

When ``idempotent`` / ``execution_semantics: idempotent`` and the fingerprint of
command + args + ``requires_paths`` file digests matches the last green run,
admit can mark the task ``completed`` with ``tq.run.cache_hit`` without spawning.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from tqdaemon import errors as tqerr
from tqdaemon._db_tasks import get_task, transition_task
from tqdaemon._time import _now
from tqdaemon.models import STATUS_COMPLETED, STATUS_QUEUED
from tqdaemon.rows import has_col, row_get


def _file_digest(path: Path, *, max_bytes: int = 64 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    try:
        size = path.stat().st_size
        h.update(f"size:{size}\n".encode())
        with path.open("rb") as fh:
            remaining = max_bytes
            while remaining > 0:
                chunk = fh.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                h.update(chunk)
                remaining -= len(chunk)
            if size > max_bytes:
                h.update(b"\ntruncated")
    except OSError as exc:
        h.update(f"missing:{exc}\n".encode())
    return h.hexdigest()


def compute_content_fingerprint(root: Path, row: Any) -> str:
    """Stable sha256 hex over command/args/requires_paths contents under ``root``."""
    h = hashlib.sha256()
    cmd = str(row_get(row, "command", "") or "")
    try:
        args = json.loads(row_get(row, "args", "[]") or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        args = []
    try:
        paths = json.loads(row_get(row, "requires_paths", "[]") or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        paths = []
    payload = {
        "command": cmd,
        "args": args,
        "requires_paths": list(paths),
        "files": {str(p): _file_digest(root / str(p)) for p in paths},
    }
    h.update(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    return h.hexdigest()


def task_wants_content_cache(row: Any) -> bool:
    try:
        if int(row_get(row, "idempotent", 0) or 0):
            return True
    except (TypeError, ValueError):
        pass
    sem = str(row_get(row, "execution_semantics", "") or "")
    return sem == "idempotent"


def last_completed_fingerprint(conn: sqlite3.Connection, project: str, task_id: str) -> str | None:
    row = conn.execute(
        "SELECT content_fingerprint FROM runs "
        "WHERE project = ? AND task_id = ? AND status = 'completed' "
        "AND content_fingerprint IS NOT NULL AND content_fingerprint != '' "
        "ORDER BY run_id DESC LIMIT 1",
        (project, task_id),
    ).fetchone()
    if row is None:
        return None
    if not has_col(row, "content_fingerprint"):
        return None
    fp = row["content_fingerprint"]
    return str(fp) if fp else None


def try_content_cache_skip(
    conn: sqlite3.Connection,
    project: str,
    task_id: str,
    *,
    root: Path,
) -> dict[str, Any] | None:
    """If fingerprint matches last green run, mark completed and return a result dict.

    Returns None when the task should run normally.
    """
    row = get_task(conn, project, task_id)
    if row is None or not task_wants_content_cache(row):
        return None
    if str(row_get(row, "status", "")) != STATUS_QUEUED:
        return None
    fp = compute_content_fingerprint(root, row)
    prev = last_completed_fingerprint(conn, project, task_id)
    if not prev or prev != fp:
        return None
    now = _now()
    ok = transition_task(
        conn,
        project,
        task_id,
        to=STATUS_COMPLETED,
        from_=STATUS_QUEUED,
        last_error_code=tqerr.RUN_CACHE_HIT,
        block_reason=None,
        finished=True,
        now=now,
    )
    if not ok:
        return None
    # Record a synthetic completed run so dependents / history see the skip.
    conn.execute(
        "INSERT INTO runs (project, task_id, status, started_at, finished_at, exit_code, "
        "last_error_code, content_fingerprint) VALUES (?, ?, 'completed', ?, ?, 0, ?, ?)",
        (project, task_id, now, now, tqerr.RUN_CACHE_HIT, fp),
    )
    conn.commit()
    return {
        "ok": True,
        "skipped": True,
        "fingerprint": fp,
        "error_code": tqerr.RUN_CACHE_HIT,
    }
