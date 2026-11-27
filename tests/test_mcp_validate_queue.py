"""Wave 9: MCP validate_queue = `tq validate [--deep]` over the queue folders."""

from __future__ import annotations

import sys
from pathlib import Path

from tqdaemon import mcp_server
from tqdaemon.config import DEFAULT_QUEUE_DIR


def _home(tmp_path: Path):
    home = tmp_path / "home"
    q = tmp_path / "proj" / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    home.mkdir()
    (home / "projects.yaml").write_text(
        f"projects:\n  p:\n    root: {(tmp_path / 'proj').as_posix()}\n", encoding="utf-8"
    )
    py = Path(sys.executable).as_posix()
    (q / "ok.yaml").write_text(f"task_id: ok\ncommand: {py}\n", encoding="utf-8")
    (q / "nocmd.yaml").write_text("task_id: nocmd\ncommand: definitely-not-a-binary-xyz\n", encoding="utf-8")
    (q / "bad.yaml").write_text("name: nope\ncommand: python\n", encoding="utf-8")
    return home


def test_tool_is_listed_and_dispatchable() -> None:
    assert any(t["name"] == "validate_queue" for t in mcp_server.TOOLS)
    assert "validate_queue" in mcp_server._HANDLERS


def test_shallow_finds_parse_errors_deep_also_finds_unrunnable_tasks(tmp_path: Path) -> None:
    home = _home(tmp_path)
    shallow = mcp_server._validate_queue(home, {})
    assert shallow["ok"] and shallow["valid"] is False and shallow["error_count"] == 1  # only bad.yaml
    deep = mcp_server._validate_queue(home, {"deep": True})
    msgs = " | ".join(e["error"] for e in deep["errors"])
    assert deep["error_count"] == 2 and "command not found" in msgs


def test_unknown_project_and_item_cap(tmp_path: Path) -> None:
    home = _home(tmp_path)
    assert mcp_server._validate_queue(home, {"project": "ghost"})["ok"] is False
    capped = mcp_server._validate_queue(home, {"deep": True, "max_items": 1})
    assert len(capped["errors"]) == 1 and capped["truncated"] is True and capped["error_count"] == 2
