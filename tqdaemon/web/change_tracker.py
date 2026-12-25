"""Cheap "has the database changed?" counter for conditional GETs.

``PRAGMA data_version`` only changes when *another* connection commits, and the web layer
uses per-thread read connections, so a dedicated long-lived connection per database file
watches it and bumps an in-process counter. The connection never writes.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
import time
from pathlib import Path

_MIN_INTERVAL_SEC = 0.25
# The dashboard token ignores hot metric/progress commits; this bounds how stale the
# non-task parts of the snapshot (badges, counters) may get.
DASHBOARD_MAX_AGE_SEC = 10.0


class ChangeTracker:
    def __init__(self, db_path: str | Path, *, min_interval: float = _MIN_INTERVAL_SEC) -> None:
        self._db_path = str(db_path)
        self._min_interval = min_interval
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._last_dv: int | None = None
        self._counter = 0
        self._checked_at = 0.0
        self._dash_counter: int | None = None
        self._dash_fp: tuple | None = None
        self._dash_seen = 0

    def token(self) -> int | None:
        """Monotonic counter that changes after any commit; ``None`` if unavailable."""
        with self._lock:
            now = time.monotonic()
            if self._conn is not None and now - self._checked_at < self._min_interval:
                return self._counter
            try:
                if self._conn is None:
                    from tqdaemon.db import open_watch_conn

                    self._conn = open_watch_conn(self._db_path, timeout=1.0)
                dv = int(self._conn.execute("PRAGMA data_version").fetchone()[0])
            except sqlite3.Error:
                self._conn = None
                return None
            if self._last_dv is not None and dv != self._last_dv:
                self._counter += 1
            self._last_dv = dv
            self._checked_at = now
            return self._counter

    def dashboard_token(self) -> str | None:
        """Change token for the queue dashboard snapshot.

        ``token()`` moves on every commit, and running tasks commit progress, metrics and resource
        samples every few seconds, so a cache keyed on it almost never hits under load. This token
        moves only when task state changes (tasks row count / newest ``updated_at``), a run is
        created, project freeze/pause flags change, or ``DASHBOARD_MAX_AGE_SEC`` passes. Live run
        fields reach the UI over SSE.
        """
        counter = self.token()
        if counter is None:
            return None
        bucket = int(time.time() // DASHBOARD_MAX_AGE_SEC)
        with self._lock:
            if self._dash_counter != counter or self._dash_fp is None:
                try:
                    assert self._conn is not None
                    # Include freeze/pause keys so Block project / pause flip the dashboard ETag
                    # immediately (otherwise the UI can 304 for up to DASHBOARD_MAX_AGE_SEC).
                    row = self._conn.execute(
                        "SELECT (SELECT COUNT(*) FROM tasks), (SELECT MAX(updated_at) FROM tasks), "
                        "(SELECT MAX(run_id) FROM runs), "
                        "(SELECT GROUP_CONCAT(key || '=' || value) FROM config "
                        "WHERE key GLOB 'project_frozen_*' OR key GLOB 'project_paused_*'), "
                        "(SELECT GROUP_CONCAT(project || level) FROM project_steer)"
                    ).fetchone()
                except (sqlite3.Error, AssertionError):
                    return None
                fp = tuple(row)
                if fp != self._dash_fp:
                    self._dash_seen += 1
                    self._dash_fp = fp
                self._dash_counter = counter
            return f"{self._dash_seen}.{bucket}"


_TRACKERS: dict[str, ChangeTracker] = {}
_TRACKERS_LOCK = threading.Lock()


def tracker_for(db_path: str | Path) -> ChangeTracker:
    key = str(db_path)
    with _TRACKERS_LOCK:
        t = _TRACKERS.get(key)
        if t is None:
            t = _TRACKERS[key] = ChangeTracker(key)
        return t


def clear_trackers() -> None:
    """Close every tracker's watch connection and forget them (tests; the cache registry). Wave E: a leaked
    connection per test database kept temp files open on Windows."""
    with _TRACKERS_LOCK:
        for t in _TRACKERS.values():
            # Under the tracker's lock: closing a connection another thread is querying crashes the process.
            with t._lock:
                conn, t._conn = t._conn, None
                if conn is not None:
                    with contextlib.suppress(sqlite3.Error):  # closing is best-effort
                        conn.close()
        _TRACKERS.clear()
