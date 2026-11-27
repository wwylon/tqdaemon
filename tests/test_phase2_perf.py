"""Phase 2 perf: exact-key task lookups, ETag list parsing, gzip static cache, worker free-VRAM."""

from __future__ import annotations

import gzip
from pathlib import Path

from tests.helpers.rows import add_task
from tqdaemon.daemon import _rows_for_keys
from tqdaemon.db import open_db
from tqdaemon.web.handler import _etag_matches, _gzip_static


def test_rows_for_keys_exact_pairs(tmp_path: Path) -> None:
    conn = open_db(tmp_path / "q.db")
    for tid in ("a", "b", "c"):
        add_task(conn, "p", tid)
    rows = _rows_for_keys(conn, "project, task_id", [("p", "a"), ("p", "c"), ("x", "a")])
    assert sorted(r["task_id"] for r in rows) == ["a", "c"]
    conn.close()


def test_etag_matches_lists_and_weak() -> None:
    assert _etag_matches('"x"', '"x"')
    assert _etag_matches('W/"x", "y"', '"x"')
    assert _etag_matches("*", '"x"')
    assert not _etag_matches('"y"', '"x"')
    assert not _etag_matches("", '"x"')


def test_gzip_static_cache_follows_etag(tmp_path: Path) -> None:
    f = tmp_path / "a.js"
    f.write_text("console.log(1);" * 200, encoding="utf-8")
    one = _gzip_static(f, '"1"')
    assert one is not None and gzip.decompress(one) == f.read_bytes()
    f.write_text("x", encoding="utf-8")
    assert gzip.decompress(_gzip_static(f, '"2"') or b"") == b"x"
