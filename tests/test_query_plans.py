"""Hot queries must use an index: a full scan of tasks/runs grows with history, not with the queue.

Each query is one the daemon tick, the queue page or the forecast runs on every refresh.
When a query here changes shape, update it here too; when one starts scanning, add an index.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tqdaemon.db import open_db

HOT_QUERIES = [
    ("open runs", "SELECT run_id FROM runs WHERE finished_at IS NULL", ()),
    (
        "runs of one task",
        "SELECT * FROM runs WHERE project = ? AND task_id = ? ORDER BY run_id DESC LIMIT 5",
        ("p", "t"),
    ),
    ("live tasks", "SELECT project, task_id FROM tasks WHERE status IN ('running','queued')", ()),
    ("one task", "SELECT * FROM tasks WHERE project = ? AND task_id = ?", ("p", "t")),
    ("project tasks by status", "SELECT task_id FROM tasks WHERE project = ? AND status = ?", ("p", "queued")),
    ("dependency lookup", "SELECT task_id, status FROM tasks WHERE project = ? AND task_id IN (?, ?)", ("p", "a", "b")),
    ("open messages", "SELECT id FROM messages WHERE project = ? AND acked_at IS NULL", ("p",)),
    ("scheduled tasks", "SELECT task_id FROM tasks WHERE schedule IS NOT NULL AND schedule != ''", ()),
]


@pytest.mark.parametrize(("name", "sql", "args"), HOT_QUERIES, ids=[q[0] for q in HOT_QUERIES])
def test_hot_query_uses_an_index(tmp_path: Path, name: str, sql: str, args: tuple) -> None:
    db = open_db(tmp_path / "q.db")
    details = [str(r[3]) for r in db.execute("EXPLAIN QUERY PLAN " + sql, args).fetchall()]
    bare = [
        d
        for d in details
        if d.startswith("SCAN ") and "USING" not in d and d.split()[1] in ("tasks", "runs", "messages")
    ]
    assert not bare, f"{name} scans without an index: {details}"
