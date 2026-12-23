"""F-403: hot queries must not full-scan tasks/messages (EXPLAIN QUERY PLAN guard)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tqdaemon.db import open_db

HOT_QUERIES = {
    "count_open": "SELECT COUNT(*) FROM messages WHERE acked_at IS NULL AND severity = 'action'",
    "cron_scan": "SELECT project, task_id FROM tasks WHERE schedule IS NOT NULL AND schedule != '' AND schedule != 'null'",
    "my_projects": "SELECT DISTINCT project FROM tasks WHERE started_by = 'x' OR submitted_by = 'x' ORDER BY project",
}


@pytest.mark.parametrize("name", sorted(HOT_QUERIES))
def test_hot_query_uses_an_index(tmp_path: Path, name: str) -> None:
    db = open_db(tmp_path / "q.db")
    plan = " | ".join(str(r[-1]) for r in db.execute("EXPLAIN QUERY PLAN " + HOT_QUERIES[name]).fetchall())
    for table in ("tasks", "messages"):
        bare = [p for p in plan.split(" | ") if p.startswith(f"SCAN {table}") and "INDEX" not in p]
        assert not bare, f"{name}: full scan of {table}: {plan}"
