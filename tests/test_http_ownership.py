"""F-260: HTTP ownership gate honors X-TQ-Operator and ?force=1."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from tests.helpers.master_worker import http_request, make_handler_env
from tqdaemon.db import open_db
from tqdaemon.ownership import ownership_from_qs


def _seed(home: Path, *, started_by: str | None, status: str = "failed") -> None:
    db = open_db(home / "queue.db")
    now = datetime.now(UTC).isoformat()
    db.execute(
        "INSERT INTO tasks (project, task_id, status, command, enqueued_at, updated_at, enabled, started_by) "
        "VALUES ('p', 't1', ?, 'true', ?, ?, 1, ?)",
        (status, now, now, started_by),
    )
    db.commit()
    db.close()


def test_ownership_from_qs_falls_back_to_header(tmp_path: Path) -> None:
    _seed(tmp_path, started_by="cursor-agent")
    conn = open_db(tmp_path / "queue.db")
    assert ownership_from_qs(conn, "p", "t1", {}) is not None
    assert ownership_from_qs(conn, "p", "t1", {}, headers={"X-TQ-Operator": "bob"}) is not None
    assert ownership_from_qs(conn, "p", "t1", {}, headers={"X-TQ-Operator": "cursor-agent"}) is None
    assert ownership_from_qs(conn, "p", "t1", {"force": ["1"]}, headers={}) is None
    # Query operator wins over a mismatched header.
    assert (
        ownership_from_qs(
            conn,
            "p",
            "t1",
            {"operator": ["cursor-agent"]},
            headers={"X-TQ-Operator": "bob"},
        )
        is None
    )
    conn.close()


def test_http_retry_accepts_operator_header(tmp_path: Path) -> None:
    H, _db, home = make_handler_env(tmp_path)
    _seed(home, started_by="cursor-agent")

    code, body = http_request(H, "POST", "/api/tasks/p/t1/retry", {})
    assert code == 403
    assert "cursor-agent" in str(body.get("error", ""))

    code, body = http_request(
        H,
        "POST",
        "/api/tasks/p/t1/retry",
        {},
        extra_headers={"X-TQ-Operator": "cursor-agent"},
    )
    assert code == 200
    assert body.get("ok") is True


def test_http_retry_force_overrides_header_mismatch(tmp_path: Path) -> None:
    H, _db, home = make_handler_env(tmp_path)
    _seed(home, started_by="cursor-agent")

    code, body = http_request(
        H,
        "POST",
        "/api/tasks/p/t1/retry",
        {},
        extra_headers={"X-TQ-Operator": "web-user"},
    )
    assert code == 403

    code, body = http_request(
        H,
        "POST",
        "/api/tasks/p/t1/retry?force=1",
        {},
        extra_headers={"X-TQ-Operator": "web-user"},
    )
    assert code == 200
    assert body.get("ok") is True


def test_f383_force_start_now_enable_are_ownership_gated(tmp_path: Path) -> None:
    H, _db, home = make_handler_env(tmp_path)
    _seed(home, started_by="cursor-agent", status="queued")
    for path in ("/api/force/p/t1", "/api/start-now/p/t1", "/api/enable/p/t1?enabled=0", "/api/tasks/p/t1/hint-reset"):
        code, body = http_request(H, "POST", path, {})
        assert code == 403, (path, code, body)
