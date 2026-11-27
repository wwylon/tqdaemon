"""Live-stream slot accounting: counted per kind, exposed in /api/status and /api/health, released on exit."""

from __future__ import annotations

import threading
import urllib.request
from pathlib import Path

from tests.helpers.master_worker import http_request, make_handler_env
from tqdaemon.web import sse
from tqdaemon.web.responses import SSE_MAX_STREAMS, BoundedThreadingHTTPServer


def test_stats_shape_and_counting() -> None:
    before = sse.sse_stats()
    assert set(before) == {"events", "logs", "open", "max"} and before["max"] == SSE_MAX_STREAMS
    sse._sse_track("logs", 2)
    sse._sse_track("events", 1)
    now = sse.sse_stats()
    assert (now["logs"], now["events"], now["open"]) == (before["logs"] + 2, before["events"] + 1, before["open"] + 3)
    sse._sse_track("logs", -5)  # never goes negative
    sse._sse_track("events", -5)
    assert sse.sse_stats()["logs"] == 0 and sse.sse_stats()["events"] == 0


def test_status_and_health_carry_the_slot_counts(tmp_path: Path) -> None:
    handler, db, _ = make_handler_env(tmp_path)
    code, status = http_request(handler, "GET", "/api/status")
    assert code == 200 and status["sse"]["max"] == SSE_MAX_STREAMS
    code, health = http_request(handler, "GET", "/api/health")
    assert code == 200 and set(health["sse"]) == {"events", "logs", "open", "max"}
    db.close()


def test_a_log_stream_holds_a_slot_and_gives_it_back(tmp_path: Path) -> None:
    handler, db, _ = make_handler_env(tmp_path)
    db.execute(
        "INSERT INTO tasks (project, task_id, command, status, enqueued_at, updated_at) "
        "VALUES ('p','t','x','completed','x','x')"
    )
    log = tmp_path / "t.log"
    log.write_text("one\n", encoding="utf-8")
    cur = db.execute(
        "INSERT INTO runs (project, task_id, status, started_at, log_path) VALUES ('p','t','completed','x',?)",
        (str(log),),
    )
    db.commit()
    srv = BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/api/logs/{cur.lastrowid}/stream"
        with urllib.request.urlopen(url, timeout=20) as r:  # noqa: S310
            r.read()  # a finished run: the stream ends by itself
        assert sse.sse_stats()["logs"] == 0  # the slot was released
    finally:
        srv.shutdown()
        srv.server_close()
        db.close()
