"""F-341: a log-stream reconnect resumes from the byte offset (header or ?last_id=) instead of resending the tail."""

from __future__ import annotations

import threading
import urllib.request
from pathlib import Path

from tests.helpers.master_worker import make_handler_env
from tqdaemon.web.responses import BoundedThreadingHTTPServer


def _serve(tmp_path: Path):
    handler, db, _ = make_handler_env(tmp_path)
    db.execute(
        "INSERT INTO tasks (project, task_id, command, status, enqueued_at, updated_at) "
        "VALUES ('p','t','x','completed','x','x')"
    )
    log = tmp_path / "t.log"
    log.write_text("first line\nsecond line\n", encoding="utf-8")
    cur = db.execute(
        "INSERT INTO runs (project, task_id, status, started_at, log_path) VALUES ('p','t','completed','x',?)",
        (str(log),),
    )
    db.commit()
    srv = BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, db, int(cur.lastrowid), log


def _read(port: int, run_id: int, query: str = "", headers: dict | None = None) -> str:
    req = urllib.request.Request(  # noqa: S310
        f"http://127.0.0.1:{port}/api/logs/{run_id}/stream{query}", headers=headers or {}
    )
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310
        return r.read().decode("utf-8")


def test_tail_has_an_offset_id_and_last_id_resumes(tmp_path: Path) -> None:
    srv, db, run_id, log = _serve(tmp_path)
    try:
        port = srv.server_address[1]
        first = _read(port, run_id)
        size = log.stat().st_size
        assert "first line" in first and f"id: {size}" in first  # the tail carries the offset it ends at
        log.write_text(log.read_text(encoding="utf-8") + "third line\n", encoding="utf-8")
        resumed = _read(port, run_id, f"?last_id={size}")  # query form (ticketed EventSource reconnect)
        assert "third line" in resumed and "first line" not in resumed
        again = _read(port, run_id, headers={"Last-Event-ID": str(size)})  # header form still works
        assert "third line" in again and "first line" not in again
    finally:
        srv.shutdown()
        srv.server_close()
        db.close()
