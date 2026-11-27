"""GET /api/failures/summary data: failed tasks grouped by error code."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.master_worker import http_request
from tests.helpers.rows import add_run, add_task
from tqdaemon.db import open_db
from tqdaemon.failure_summary import failure_summary


def _db(tmp_path: Path):
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "a", status="failed", last_error_code="tq.run.oom")
    add_task(conn, "p", "b", status="failed", last_error_code="tq.run.oom")
    add_task(conn, "q", "c", status="failed")  # no code: falls back to the run's category, else "exit"
    add_task(conn, "q", "d", status="unknown")
    add_task(conn, "q", "e", status="completed", last_error_code="tq.run.oom")  # not failed: ignored
    add_task(conn, "q", "f", status="failed", enabled=0)  # disabled: ignored
    for p, t in (("p", "a"), ("p", "b"), ("q", "c"), ("q", "d")):
        add_run(conn, p, t, status="failed")
    conn.execute("UPDATE runs SET error_category = 'crash' WHERE task_id = 'd'")
    conn.commit()
    return conn


def test_groups_by_code_largest_first(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    out = failure_summary(conn)
    assert out["total"] == 4
    assert [(g["code"], g["count"]) for g in out["codes"]] == [("tq.run.oom", 2), ("crash", 1), ("exit", 1)]
    oom = out["codes"][0]
    assert sorted(oom["tasks"]) == ["p/a", "p/b"] and oom["projects"] == ["p"]
    conn.close()


def test_project_scope_and_window(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    assert [g["code"] for g in failure_summary(conn, project="q")["codes"]] == ["crash", "exit"]
    assert failure_summary(conn, projects=[])["codes"] == []
    # Failures that ended before the window are left out.
    conn.execute("UPDATE runs SET finished_at = '2000-01-01T00:00:00'")
    conn.execute("UPDATE tasks SET finished_at = NULL, updated_at = '2000-01-01T00:00:00'")
    conn.commit()
    assert failure_summary(conn, hours=24)["total"] == 0
    conn.close()


def test_endpoint_returns_summary(mw_handler) -> None:  # noqa: ANN001 - shared fixture
    handler_cls, db, _home = mw_handler
    add_task(db, "p", "a", status="failed", last_error_code="tq.run.oom")
    code, body = http_request(handler_cls, "GET", "/api/failures/summary?hours=24")
    assert code == 200 and isinstance(body, dict)
    assert body["total"] == 1 and body["codes"][0]["code"] == "tq.run.oom"
