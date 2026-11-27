"""F-306: idle connections are dropped quickly before headers; normal requests are unaffected."""

from __future__ import annotations

import socket
import threading
import time
import urllib.request
from pathlib import Path

from tests.helpers.master_worker import make_handler_env
from tqdaemon.web.responses import BoundedThreadingHTTPServer


def test_idle_socket_is_closed_but_requests_work(tmp_path: Path) -> None:
    handler, db, _ = make_handler_env(tmp_path)
    handler.timeout = 1  # the production default is 10 s; shrink it for the test
    srv = BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        idle = socket.create_connection(("127.0.0.1", port))
        idle.settimeout(8)
        t0 = time.monotonic()
        assert idle.recv(1) == b""  # server closed the silent connection
        assert time.monotonic() - t0 < 6
        idle.close()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=10) as r:  # noqa: S310
            assert r.status == 200
    finally:
        srv.shutdown()
        srv.server_close()
        db.close()
