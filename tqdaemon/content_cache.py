"""Content-addressed skip for idempotent tasks (C-033).

When a task opts in with ``cache: content`` (it must be idempotent) and the fingerprint of
command, args, env and the contents of ``requires_paths`` matches the last green run,
admit can mark the task ``completed`` with ``tq.run.cache_hit`` without spawning.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from tqdaemon import errors as tqerr
from tqdaemon._db_tasks import get_task, transition_task
from tqdaemon._time import _now
from tqdaemon.finalize_hooks import apply_finalize_wake_hooks
from tqdaemon.jsonutil import json_list
from tqdaemon.models import STATUS_COMPLETED, STATUS_QUEUED
from tqdaemon.rows import has_col, row_get

_log = logging.getLogger(__name__)


FULL_HASH_BYTES = 64 * 1024 * 1024  # larger files: this much content, plus size and modification time
HASH_WAIT_SEC = 0.5  # how long an admission tick waits for the hash; after that the task starts on a later tick
HASH_MAX_AGE_SEC = 60.0  # an older unused result is hashed again: the files may have changed since


def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    try:
        st = path.stat()
        h.update(f"size:{st.st_size}\n".encode())
        if st.st_size > FULL_HASH_BYTES:
            h.update(f"mtime:{st.st_mtime_ns}\n".encode())
        with path.open("rb") as fh:
            remaining = FULL_HASH_BYTES
            while remaining > 0:
                chunk = fh.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                h.update(chunk)
                remaining -= len(chunk)
    except OSError as exc:
        h.update(f"missing:{exc}\n".encode())
    return h.hexdigest()


def _dir_digest(root: Path) -> str:
    """Digest of a directory: relative path, size and modification time of every file below it."""
    h = hashlib.sha256(b"dir\n")

    def _unreadable(exc: OSError) -> None:
        h.update(f"missing:{exc}\n".encode())

    for base, dirs, files in os.walk(root, onerror=_unreadable):
        dirs.sort()
        for name in sorted(files):
            path = Path(base, name)
            try:
                st = path.stat()
                seen = f"{st.st_size}:{st.st_mtime_ns}"
            except OSError as exc:
                seen = f"missing:{exc}"
            h.update(f"{path.relative_to(root).as_posix()}\0{seen}\n".encode("utf-8", "surrogatepass"))
    return h.hexdigest()


def _path_digest(path: Path) -> str:
    return _dir_digest(path) if path.is_dir() else _file_digest(path)


def _spec(row: Any) -> dict[str, Any]:
    """What the task declares: command, args, env and the paths it reads."""
    try:
        env = json.loads(row_get(row, "env", "{}") or "{}")
    except (TypeError, ValueError):
        env = {}
    return {
        "command": str(row_get(row, "command", "") or ""),
        "args": json_list(row_get(row, "args", "[]")),
        "env": env,
        "requires_paths": [str(p) for p in json_list(row_get(row, "requires_paths", "[]"))],
    }


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def compute_content_fingerprint(root: Path, row: Any) -> str:
    """sha256 hex over command, args, env and what is in ``requires_paths`` (relative to ``root``)."""
    spec = _spec(row)
    files = {p: _path_digest(root / p) for p in spec["requires_paths"]}
    return hashlib.sha256(_dump({**spec, "files": files}).encode()).hexdigest()


class _Hashing:
    """One background hash of a task's inputs, so a large input never holds up the scheduler tick."""

    def __init__(self, root: Path, row: Any) -> None:
        self.fingerprint: str | None = None
        self.finished_at = 0.0
        self.done = threading.Event()
        threading.Thread(target=self._run, args=(root, row), daemon=True, name="tq-content-hash").start()

    def _run(self, root: Path, row: Any) -> None:
        try:
            self.fingerprint = compute_content_fingerprint(root, row)
        except Exception:  # noqa: BLE001 - no fingerprint means the task simply runs
            _log.warning("content fingerprint failed", exc_info=True)
        finally:
            self.finished_at = time.monotonic()
            self.done.set()


_hashing: dict[str, _Hashing] = {}  # root + task spec -> hash in progress or not yet used (scheduler thread only)


def fingerprint_before_start(root: Path, row: Any, *, wait_sec: float | None = None) -> tuple[bool, str | None]:
    """(ready, fingerprint). Not ready: still hashing, ask again on a later tick. (True, None): hashing failed."""
    key = _dump([str(root), str(row_get(row, "project", "")), str(row_get(row, "task_id", "")), _spec(row)])
    job = _hashing.get(key)
    if job is not None and job.done.is_set() and time.monotonic() - job.finished_at > HASH_MAX_AGE_SEC:
        job = None
    if job is None:
        for old in [k for k, j in _hashing.items() if j.done.is_set()]:
            if time.monotonic() - _hashing[old].finished_at > HASH_MAX_AGE_SEC:
                del _hashing[old]
        job = _hashing[key] = _Hashing(root, row)
    if not job.done.wait(HASH_WAIT_SEC if wait_sec is None else wait_sec):
        return False, None
    _hashing.pop(key, None)
    return True, job.fingerprint


def task_wants_content_cache(row: Any) -> bool:
    """Only tasks with YAML ``cache: content`` (stored as tasks.content_cache) use the cache.

    It used to apply to every idempotent task, which silently skipped re-runs whose real inputs
    (env, databases, network data) had changed (globeflo, 2026-12-21).
    """
    try:
        return bool(int(row_get(row, "content_cache", 0) or 0))
    except (TypeError, ValueError):
        return False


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
    fingerprint: str | None = None,
) -> dict[str, Any] | None:
    """If fingerprint (computed here when not given) matches last green run, mark completed and return a result dict.

    Returns None when the task should run normally.
    """
    row = get_task(conn, project, task_id)
    if row is None or not task_wants_content_cache(row):
        return None
    if str(row_get(row, "status", "")) != STATUS_QUEUED:
        return None
    if int(row_get(row, "cache_bypass", 0) or 0):
        return None  # an explicit retry (tq retry, UI, MCP) always runs
    fp = fingerprint or compute_content_fingerprint(root, row)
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
    # Same wake-ups as a real green run; nothing ran, so there is nothing to tear down.
    apply_finalize_wake_hooks(conn, project, task_id, STATUS_COMPLETED, task_row=row, run_teardown=False)
    return {
        "ok": True,
        "skipped": True,
        "fingerprint": fp,
        "error_code": tqerr.RUN_CACHE_HIT,
    }
