"""F-346: static/sync files are streamed from the open handle, not read whole into memory."""

from __future__ import annotations

import inspect
import threading
import urllib.request
from pathlib import Path

from tests.helpers.master_worker import make_handler_env
from tqdaemon.web.handler import Handler
from tqdaemon.web.responses import BoundedThreadingHTTPServer


def test_serve_file_does_not_read_the_whole_file() -> None:
    src = inspect.getsource(Handler._serve_file)
    assert "read_bytes" not in src and "copyfileobj" in src


def test_large_file_arrives_intact_with_etag_revalidation(tmp_path: Path) -> None:
    handler, db, _ = make_handler_env(tmp_path)
    big = tmp_path / "big.bin"
    payload = bytes(range(256)) * (1 << 14)  # 4 MiB
    big.write_bytes(payload)
    srv = BoundedThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    served: list = []

    def get_with(self, *a, **k):  # route one request through the real _serve_file
        served.append(1)
        self._serve_file(big, "application/octet-stream")

    handler._serve_docs = get_with  # any cheap GET route that ends in _serve_file
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/docs/x"
        with urllib.request.urlopen(url, timeout=20) as r:  # noqa: S310
            body = r.read()
            etag = r.headers["ETag"]
            assert int(r.headers["Content-Length"]) == len(payload) and r.headers["X-TQ-Service"].startswith("tqdaemon")
        assert body == payload
        req = urllib.request.Request(url, headers={"If-None-Match": etag})  # noqa: S310
        try:
            urllib.request.urlopen(req, timeout=20)  # noqa: S310
            raise AssertionError("expected 304")
        except urllib.error.HTTPError as e:
            assert e.code == 304
    finally:
        srv.shutdown()
        srv.server_close()
        db.close()
