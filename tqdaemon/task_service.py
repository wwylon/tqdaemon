"""Task operations shared by the CLI and the web UI.

First slice of a service layer: code that both ``web/`` and ``_cli_*`` need lives here, so the web package
does not import the CLI (see ``tests/test_layering.py``). Functions take an open connection and return plain values.
"""

from __future__ import annotations

import sqlite3

# Statuses where enabled=true does not admit a new run (need tq retry).
ENABLED_TERMINAL_STATUSES = frozenset(
    {"completed", "failed", "interrupted", "stopped", "suspended", "unknown", "cancelled"}
)


def reset_task_peaks(conn: sqlite3.Connection, project: str, task_id: str, *, run_id: int | None = None) -> int:
    """Null out finished-run peak RAM/VRAM so they stop feeding admission hints. Returns rows cleared."""
    sql = (
        "UPDATE runs SET peak_ram_gib = NULL, peak_vram_gib = NULL "
        "WHERE project = ? AND task_id = ? AND status != 'running'"
    )
    params: list = [project, task_id]
    if run_id is not None:
        sql += " AND run_id = ?"
        params.append(run_id)
    n = conn.execute(sql, params).rowcount
    conn.commit()
    return int(n or 0)
