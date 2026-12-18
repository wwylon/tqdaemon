"""C-042: SQLite query-count ratchets for timeline / status / dashboard."""

from __future__ import annotations

import json
from pathlib import Path

from tests.test_timeline_perf import _seed
from tests.test_web_routes import _make_handler, _make_request
from tqdaemon import timeline_forecast as tf
from tqdaemon.db import open_db, set_project_limit
from tqdaemon.web.sse import clear_status_snapshot_cache


def _count_queries(conn, fn) -> tuple[int, object]:
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    try:
        result = fn()
    finally:
        conn.set_trace_callback(None)
    n = sum(1 for s in seen if s and not str(s).upper().startswith("PRAGMA"))
    return n, result


def test_timeline_forecast_query_count_bounded(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    tf._cache.clear()
    _seed(db, 80, runs=1)
    set_project_limit(db, "proj", "max_tasks", 4)
    n, data = _count_queries(db, lambda: tf.cached_forecast(db, hours=6, project="proj", limit=40))
    assert data["total_bars"] > 0
    # Catastrophic N+1 would be hundreds of statements per task.
    assert n < 250, f"timeline forecast issued {n} SQL statements"


def test_status_and_dashboard_query_counts(tmp_path: Path) -> None:
    HandlerClass, db = _make_handler(tmp_path)
    _seed(db, 40, runs=1)
    clear_status_snapshot_cache()

    # Capture SQL on the shared handler DB connection during the HTTP call.
    seen: list[str] = []
    db.set_trace_callback(seen.append)
    try:
        code, body = _make_request(HandlerClass, "GET", "/api/status")
    finally:
        db.set_trace_callback(None)
    assert code == 200
    assert isinstance(json.loads(body), dict)
    n_status = sum(1 for s in seen if s and not str(s).upper().startswith("PRAGMA"))
    assert n_status < 80, f"/api/status issued {n_status} SQL statements"

    clear_status_snapshot_cache()
    seen.clear()
    db.set_trace_callback(seen.append)
    try:
        code2, body2 = _make_request(HandlerClass, "GET", "/api/dashboard?tab=queue")
    finally:
        db.set_trace_callback(None)
    assert code2 == 200
    assert isinstance(json.loads(body2), dict)
    n_dash = sum(1 for s in seen if s and not str(s).upper().startswith("PRAGMA"))
    assert n_dash < 200, f"/api/dashboard issued {n_dash} SQL statements"
