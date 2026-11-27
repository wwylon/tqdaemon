"""F-354: nothing may share the daemon's port (Windows SO_REUSEADDR co-binding caused the Nov 2026 outage)."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tqdaemon.web import bind_exclusive
from tqdaemon.web.responses import BoundedThreadingHTTPServer


class _H(BaseHTTPRequestHandler):
    pass


def test_second_daemon_server_cannot_share_the_port() -> None:
    first = BoundedThreadingHTTPServer(("127.0.0.1", 0), _H)
    port = first.server_address[1]
    try:
        with pytest.raises(RuntimeError, match="already in use"):
            bind_exclusive(BoundedThreadingHTTPServer, "127.0.0.1", port, _H, wait_sec=0.2)
    finally:
        first.server_close()


def test_stray_http_server_cannot_join_the_daemon_port() -> None:
    """The exact incident: ``python -m http.server`` (HTTPServer, SO_REUSEADDR) next to the daemon."""
    daemon = BoundedThreadingHTTPServer(("127.0.0.1", 0), _H)
    port = daemon.server_address[1]
    try:
        with pytest.raises(OSError):
            HTTPServer(("127.0.0.1", port), _H)
    finally:
        daemon.server_close()


def test_daemon_cannot_join_a_stray_listener() -> None:
    stray = HTTPServer(("127.0.0.1", 0), _H)
    port = stray.server_address[1]
    try:
        with pytest.raises(RuntimeError, match="already in use"):
            bind_exclusive(BoundedThreadingHTTPServer, "127.0.0.1", port, _H, wait_sec=0.2)
    finally:
        stray.server_close()
