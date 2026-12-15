"""Phase 0 (slow queue panel under load): task priority, status-rank index, dashboard token."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.helpers.rows import add_task
from tqdaemon import platform_proc
from tqdaemon.config import validate_config
from tqdaemon.db import open_db
from tqdaemon.web.change_tracker import ChangeTracker
from tqdaemon.web.responses import _queue_order_by


def test_task_cpu_priority_config_enum() -> None:
    assert validate_config("task_cpu_priority", "below_normal") is None
    assert validate_config("task_cpu_priority", "idle") is None
    assert validate_config("task_cpu_priority", "realtime") is not None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows priority classes")
def test_apply_task_priority_windows_flags() -> None:
    kw = platform_proc.apply_task_priority({"creationflags": 0x200}, "below_normal")
    assert kw["creationflags"] == 0x200 | 0x4000
    # explicit NORMAL class: a task must not inherit the daemon's above-normal class
    assert platform_proc.apply_task_priority({}, "normal") == {"creationflags": 0x20}


def test_status_sort_uses_expression_index(tmp_path: Path) -> None:
    conn = open_db(tmp_path / "q.db")
    order = _queue_order_by("status", "asc")
    plan = " ".join(
        str(r[3]) for r in conn.execute(f"EXPLAIN QUERY PLAN SELECT t.rowid FROM tasks t ORDER BY {order}, t.rowid")
    )
    assert "idx_tasks_status_rank" in plan
    conn.close()


def _add_task(conn, tid: str) -> None:
    add_task(conn, "p", tid, updated_at=f"2026-11-26T00:00:0{tid[-1]}")


def test_dashboard_token_ignores_non_task_commits(tmp_path: Path) -> None:
    db = tmp_path / "q.db"
    conn = open_db(db)
    _add_task(conn, "t1")
    tr = ChangeTracker(db, min_interval=0.0)
    t0 = tr.dashboard_token()
    # A commit that does not touch tasks/runs (metrics-like write) keeps the token.
    conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('zz_probe', '1')")
    conn.commit()
    assert tr.dashboard_token() == t0
    # Freeze/pause flags are operator-visible on the dashboard — they must move the token.
    conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('project_frozen_p', '1')")
    conn.commit()
    t1 = tr.dashboard_token()
    assert t1 != t0
    # A task state change moves it again.
    _add_task(conn, "t2")
    assert tr.dashboard_token() != t1
    conn.close()
