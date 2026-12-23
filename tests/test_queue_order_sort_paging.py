"""R6 (code health 2026-12-21): project-scoped sort=order pages match a full sort of all rows."""

from __future__ import annotations

import pytest

from tests.helpers.rows import add_run, add_task
from tqdaemon.db import open_db
from tqdaemon.timeline_forecast import forecast_order_map
from tqdaemon.web.responses import _get_queue_response


@pytest.mark.parametrize("sort_dir", ["asc", "desc"])
def test_order_pages_match_reference(tmp_path, sort_dir) -> None:
    conn = open_db(tmp_path / "q.db")
    for i in range(60):
        add_task(conn, "p", f"t{i:02d}", status="queued" if i % 3 else "completed", priority=i % 4)
    add_task(conn, "other", "x")
    conn.commit()
    fmap = forecast_order_map(conn, hours=24, project="p")
    mul = 1 if sort_dir == "asc" else -1

    def ref_key(k):
        info = fmap.get(k)
        return (
            (int(info["order"]) if info else 10**9) * mul,
            (float(info["start_sec"]) if info else 10**9) * mul,
            k[0],
            k[1],
        )

    expected = sorted((("p", f"t{i:02d}") for i in range(60)), key=ref_key)
    got = []
    for offset in range(0, 60, 25):
        page = _get_queue_response(conn, project="p", limit=25, offset=offset, sort="order", sort_dir=sort_dir)
        got += [(t["project"], t["task_id"]) for t in page["tasks"]]
        assert all("status" in t for t in page["tasks"])
    assert got == expected


def test_deps_sort_with_worker_filter_returns_full_rows(tmp_path) -> None:
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "up", status="failed")
    add_task(conn, "p", "down", depends_on='["up"]')
    add_task(conn, "p", "other")
    for tid in ("up", "down"):
        add_run(conn, "p", tid, status="failed", worker_id="w1")
    add_run(conn, "p", "other", status="completed", worker_id="w2")
    page = _get_queue_response(conn, project="p", worker="w1", limit=10, sort="deps")
    assert [t["task_id"] for t in page["tasks"]] == ["up", "down"]
    assert all(t.get("status") for t in page["tasks"])
