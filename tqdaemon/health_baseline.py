"""One line a week with the daemon's own speed, so a slow-down shows without a review.

``<home>/health_baseline.jsonl`` gets a line at most every ``EVERY_DAYS`` (written by the daemon's hourly
maintenance); ``tq doctor`` compares the running daemon with the last line.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from tqdaemon import __version__, tick_profile
from tqdaemon import errors as tqerr

FILE = "health_baseline.jsonl"
EVERY_DAYS = 7
MIN_UPTIME_SEC = 3600  # the first hour (start-up, cold caches) is not typical


def last_baseline(home: Path) -> dict[str, Any] | None:
    try:
        lines = (home / FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a line cut by a crash
        if isinstance(row, dict) and row.get("at"):
            return row
    return None


def record_if_due(home: Path, conn: sqlite3.Connection, *, now: datetime | None = None) -> bool:
    """Append this week's line when the last one is older than ``EVERY_DAYS``. True when written."""
    now = now or datetime.now(UTC)
    snap = tick_profile.snapshot()
    tick = snap["tick_phases"].get("tick_total")
    if snap["uptime_sec"] < MIN_UPTIME_SEC or not tick:
        return False
    since = (now - timedelta(days=EVERY_DAYS)).isoformat()
    last = last_baseline(home)
    if last is not None and str(last["at"]) > since:
        return False
    ram_stops = conn.execute(
        "SELECT COUNT(*) FROM runs WHERE last_error_code = ? AND finished_at >= ?", (tqerr.STOP_RAM, since)
    ).fetchone()[0]
    row = {
        "at": now.isoformat(),
        "version": __version__,
        "tick_p50_ms": tick["p50_ms"],
        "tick_p95_ms": tick["p95_ms"],
        "cpu_pct_avg_one_core": snap["cpu_pct_avg_one_core"],
        "ram_stops_7d": ram_stops,
        "api_p95_ms": {r["op"]: r["p95_ms"] for r in snap["api_latency"]},
    }
    with (home / FILE).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return True
