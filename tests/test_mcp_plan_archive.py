"""MCP queue_plan (= `tq plan --json`) and archive_tasks (= `tq archive --task-glob`, dry run by default)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.helpers.rows import add_task
from tqdaemon import config as tqconfig
from tqdaemon import mcp_server
from tqdaemon.db import open_db


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "proj").mkdir()
    (home / "projects.yaml").write_text(
        f"projects:\n  p:\n    root: {(tmp_path / 'proj').as_posix()}\n  q:\n    root: {(tmp_path / 'proj').as_posix()}\n",
        encoding="utf-8",
    )
    db = open_db(tqconfig.db_path(home))
    old = (datetime.now(UTC) - timedelta(days=10)).isoformat()
    add_task(db, project="p", task_id="old_fail", status="failed", finished_at=old)
    add_task(db, project="p", task_id="keep_fail", status="failed", finished_at=old)
    add_task(db, project="p", task_id="waiting", status="queued", priority=50)
    add_task(db, project="q", task_id="other", status="queued", priority=60)
    db.commit()
    db.close()
    return home


def test_tools_are_listed() -> None:
    names = {t["name"] for t in mcp_server.TOOLS}
    assert {"queue_plan", "archive_tasks"} <= names <= set(mcp_server._HANDLERS)


def test_queue_plan_filters_project_but_keeps_global_position(tmp_path: Path) -> None:
    home = _home(tmp_path)
    full = mcp_server._queue_plan(home, {})
    assert [e["task_id"] for e in full["tasks"]][:2] == ["other", "waiting"]
    mine = mcp_server._queue_plan(home, {"project": "p"})
    assert [(e["task_id"], e["position"]) for e in mine["tasks"]] == [("waiting", 2)]


def test_archive_tasks_dry_run_by_default_then_archives_only_listed(tmp_path: Path) -> None:
    home = _home(tmp_path)
    dry = mcp_server._archive_tasks(home, {"project": "p", "task_ids": ["old_fail"]})
    assert dry["ok"] and dry["dry_run"] and [t["task_id"] for t in dry["tasks"]] == ["old_fail"]
    real = mcp_server._archive_tasks(home, {"project": "p", "task_ids": ["old_fail", "waiting"], "dry_run": False})
    assert real["ok"] and real["archived"] == 1  # queued tasks are never archived
    db = open_db(tqconfig.db_path(home))
    left = {r["task_id"] for r in db.execute("SELECT task_id FROM tasks WHERE project = 'p'")}
    db.close()
    assert left == {"keep_fail", "waiting"}


def test_archive_tasks_rejects_globs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="exact ids"):
        mcp_server._archive_tasks(_home(tmp_path), {"project": "p", "task_ids": ["old_*"]})
