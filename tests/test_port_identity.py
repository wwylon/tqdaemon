"""F-355: a client can tell tqdaemon from a stray server on the same port."""

from __future__ import annotations

import threading
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

from tqdaemon.master_client import api_request, via_master


def _stray(tmp_path: Path):
    class Quiet(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(tmp_path), **kw)

        def log_message(self, *a):  # noqa: D401
            pass

    srv = HTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_stray_http_server_is_reported_not_offline(tmp_path: Path, monkeypatch) -> None:
    srv = _stray(tmp_path)
    try:
        monkeypatch.setenv("TQ_MASTER", f"http://127.0.0.1:{srv.server_address[1]}")
        monkeypatch.setenv("TQ_AUTH_TOKEN", "x")
        # via_master sends a 2 s /api/status probe first; on a loaded CI host it timed out and the
        # "unreachable" answer has no foreign_port_holder key. The probe timeout is not what this test checks.
        monkeypatch.setattr("tqdaemon.master_client._PROBE_TIMEOUT_SEC", 60.0)
        resp = api_request(tmp_path, "GET", "/api/status", timeout=60.0)  # a loaded CI host is slow
        assert resp is not None and resp.get("foreign_port_holder") is True, resp
        assert "not tqdaemon" in resp["error"]
        via = via_master(tmp_path, "POST", "/api/cli/add", body={"project": "p", "yaml_text": "x"}, timeout=60.0)
        assert via is not None and via["foreign_port_holder"] is True  # not None: callers must not fall back to SQLite
    finally:
        srv.shutdown()
        srv.server_close()


def test_daemon_responses_carry_service_header(tmp_path: Path) -> None:
    import urllib.request

    from tests.helpers.master_worker import make_handler_env
    from tqdaemon.web.responses import BoundedThreadingHTTPServer

    handler, db, _db_path = make_handler_env(tmp_path)
    srv = BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/status", timeout=10) as r:  # noqa: S310
            assert str(r.headers.get("X-TQ-Service", "")).startswith("tqdaemon")
    finally:
        srv.shutdown()
        srv.server_close()
        db.close()
