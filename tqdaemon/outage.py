"""Is the scheduler alive? Asked by the commands that read SQLite directly (`tq list`, `why`, `metrics`, `wait`).

The database keeps the last known states when the daemon dies: "running" tasks, block reasons and ETAs then look
live although nothing moves (six-hour outage of 2026-12-23).
"""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from tqdaemon._cli_helpers import _daemon_running
from tqdaemon.config import MASTER_LEASE_TTL_SEC, db_path
from tqdaemon.db import latest_daemon_event, master_holder_process_dead, open_ro


@dataclass(frozen=True)
class DaemonDown:
    """No daemon schedules this queue. ``since`` = its last sign of life (epoch seconds), None when not known."""

    since: float | None
    process_alive: bool = False  # a daemon process exists, but it does not hold the master lease

    @property
    def text(self) -> str:
        if self.process_alive:
            return (
                "a daemon process exists but does not run the queue (starting, or hung); "
                "states may be old. Check with `tq doctor`."
            )
        when = f" since {datetime.fromtimestamp(self.since):%Y-%m-%d %H:%M}" if self.since else ""
        return f"the daemon is down{when}: no task starts, and the states shown may be old. Start it with `tq start`."


def _last_sign(conn: sqlite3.Connection, expires_at: int) -> float | None:
    """Newest of the last lease renewal and the last recorded daemon start / shutdown."""
    signs = [float(expires_at - MASTER_LEASE_TTL_SEC)] if expires_at > MASTER_LEASE_TTL_SEC else []
    event = latest_daemon_event(conn)
    if event is not None:
        signs.append(datetime.fromisoformat(str(event["ts"])).timestamp())
    return max(signs) if signs else None


def daemon_down(home: Path) -> DaemonDown | None:
    """None while a daemon holds the lease (or when this cannot be told); else what is known about the outage.

    The lease decides, not the pid file: a stopped daemon's process can stay alive. An explicit ``TQ_MASTER``
    is another machine's daemon, which this check cannot see.
    """
    if (os.environ.get("TQ_MASTER") or "").strip() or not db_path(home).is_file():
        return None
    try:
        # Not open_db: it refuses a newer schema, and a `tq wait` that outlives an update still runs the old code.
        conn = open_ro(db_path(home))
        try:
            row = conn.execute("SELECT holder, expires_at FROM master_lease WHERE singleton=1").fetchone()
            expires_at = int(row["expires_at"] or 0) if row else 0
            if row and expires_at > time.time() and not master_holder_process_dead(str(row["holder"])):
                return None
            return DaemonDown(_last_sign(conn, expires_at), process_alive=_daemon_running(home) is not None)
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return None


def warn_if_down(home: Path) -> DaemonDown | None:
    """Print one WARNING line on stderr (stdout stays parseable) when no daemon runs the queue."""
    down = daemon_down(home)
    if down is not None:
        print(f"WARNING: {down.text}", file=sys.stderr)
    return down


def down_probe(home: Path) -> Callable[[], tuple[float, str] | None]:
    """For ``wait_for``: (seconds already down, text), or None while a daemon runs the queue."""

    def probe() -> tuple[float, str] | None:
        down = daemon_down(home)
        if down is None:
            return None
        # A live process may be starting, or waking after the computer slept: count only what the wait itself sees.
        known = down.since is not None and not down.process_alive
        return (max(0.0, time.time() - float(down.since or 0)) if known else 0.0), down.text

    return probe
