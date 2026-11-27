"""F-301: the standby server refuses browser-style requests (CSRF / DNS rebinding) for import and promote."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tqdaemon.db import open_db
from tqdaemon.web import bind_exclusive
from tqdaemon.web.responses import BoundedThreadingHTTPServer
from tqdaemon.web.standby import StandbyHandler


@pytest.fixture
def standby(tmp_path: Path):
    conn = open_db(tmp_path / "queue.db")
    event = threading.Event()

    class Bound(StandbyHandler):
        _conn_box = [conn]
        _home = tmp_path
        _promote_event = event

    srv = bind_exclusive(BoundedThreadingHTTPServer, "127.0.0.1", 0, Bound, wait_sec=1)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1], event
    finally:
        srv.shutdown()
        srv.server_close()
        conn.close()


def _post(port: int, path: str, headers: dict[str, str]) -> tuple[int, dict]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=b"", method="POST", headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_cli_style_promote_still_works(standby) -> None:
    port, event = standby
    code, body = _post(port, "/api/promote", {})
    assert code == 200 and body["ok"] and event.is_set()


def test_cross_site_and_foreign_origin_refused(standby) -> None:
    port, event = standby
    assert _post(port, "/api/promote", {"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert _post(port, "/api/promote", {"Origin": "http://evil.example"})[0] == 403
    assert not event.is_set()


def test_rebound_host_refused_without_token(standby) -> None:
    port, event = standby
    code, body = _post(port, "/api/promote", {"Host": "evil.example:8765"})
    assert code == 403 and "Host" in body["error"]
    assert not event.is_set()


def test_f375_other_localhost_port_refused(standby) -> None:
    """F-375: a page on localhost:3000 (same-site, other port) must not promote the standby."""
    port, event = standby
    assert _post(port, "/api/promote", {"Origin": "http://localhost:3000", "Host": f"localhost:{port}"})[0] == 403
    assert _post(port, "/api/promote", {"Sec-Fetch-Site": "same-site"})[0] == 403
    assert _post(port, "/api/promote", {"Origin": f"http://localhost:{port}", "Host": f"localhost:{port}"})[0] == 403
    assert not event.is_set()
