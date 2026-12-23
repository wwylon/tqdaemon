"""Code health 2026-12-21 (R10): sibling/group peak lookups run once per group, same answers."""

from __future__ import annotations

from tests.helpers.rows import add_run, add_task
from tqdaemon import scheduler
from tqdaemon.db import open_db
from tqdaemon.estimate import estimate_task_resources


def _db(tmp_path):
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "seen", grp="g")
    rid = add_run(conn, "p", "seen", status="completed")
    conn.execute("UPDATE runs SET peak_ram_gib = 6.0 WHERE run_id = ?", (rid,))
    for i in range(20):
        add_task(conn, "p", f"new{i}", grp="g")
    conn.commit()
    return conn


def test_group_estimate_unchanged_by_the_cache(tmp_path) -> None:
    conn = _db(tmp_path)
    plain = [estimate_task_resources(conn, "p", f"new{i}") for i in range(20)]
    cache: dict = {}
    cached = [estimate_task_resources(conn, "p", f"new{i}", cache=cache) for i in range(20)]
    assert plain == cached
    assert cached[0]["source"] == "group"
    assert cached[0]["ram_gib"] == 6.0


def test_group_lookup_runs_once_for_many_tasks(tmp_path) -> None:
    conn = _db(tmp_path)
    cache: dict = {}
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    for i in range(20):
        estimate_task_resources(conn, "p", f"new{i}", cache=cache)
    conn.set_trace_callback(None)
    assert sum("t.grp = " in s for s in statements) == 1


def test_scheduler_cache_drops_proxy_entries_on_new_runs(tmp_path) -> None:
    conn = _db(tmp_path)
    shared = scheduler._shared_estimate_cache(conn)
    estimate_task_resources(conn, "p", "new0", cache=shared)
    assert any(isinstance(k[0], str) and k[0].startswith("~") for k in shared)
    rid = add_run(conn, "p", "seen", status="completed")
    conn.execute("UPDATE runs SET peak_ram_gib = 9.0 WHERE run_id = ?", (rid,))
    conn.commit()
    shared = scheduler._shared_estimate_cache(conn)
    assert not any(isinstance(k[0], str) and k[0].startswith("~") for k in shared)
