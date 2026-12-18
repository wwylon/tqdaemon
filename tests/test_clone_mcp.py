"""C-050: MCP clone_task + HTTP /api/cli/clone."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.master_worker import http_request, make_handler_env
from tests.helpers.rows import add_task
from tqdaemon.config import DEFAULT_QUEUE_DIR, Project
from tqdaemon.db import open_db
from tqdaemon.mcp_server import _call_tool


def _seed_project(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    src = q / "src.yaml"
    src.write_text(
        "task_id: src\ncommand: true\npriority: 40\nresources:\n  ram_gib: 1\n",
        encoding="utf-8",
    )
    proj = Project(name="demo", root=root, queue_dir=q)
    db = open_db(home / "queue.db")
    add_task(db, "demo", "src", yaml_source=str(src))
    return home, proj, db


def test_mcp_clone_task(tmp_path: Path, monkeypatch) -> None:
    home, proj, db = _seed_project(tmp_path)
    monkeypatch.setenv("TQDAEMON_HOME", str(home))
    (home / "projects.yaml").write_text(
        f"projects:\n  demo:\n    root: {proj.root.as_posix()}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tqdaemon.mcp_server._sync_project", lambda h, args: {"ok": True, "synced": 1})
    monkeypatch.setattr("tqdaemon.config.load_projects", lambda _h: {"demo": proj})
    out = _call_tool(
        home,
        "clone_task",
        {"project": "demo", "task_id": "src", "new_task_id": "dst", "overrides": {"priority": 90}},
    )
    assert out["ok"] and out["task_id"] == "dst"
    text = Path(out["path"]).read_text(encoding="utf-8")
    assert "priority: 90" in text
    db.close()


def test_http_cli_clone(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    src = q / "src.yaml"
    src.write_text(
        "task_id: src\ncommand: true\npriority: 40\nresources:\n  ram_gib: 1\n",
        encoding="utf-8",
    )
    proj = Project(name="demo", root=root, queue_dir=q)
    H, hdb, _ = make_handler_env(home, projects={"demo": proj})
    add_task(hdb, "demo", "src", yaml_source=str(src))
    code, data = http_request(
        H,
        "POST",
        "/api/cli/clone",
        {"project": "demo", "task_id": "src", "new_task_id": "http-dst", "overrides": {"priority": 55}},
    )
    assert code == 200 and data["ok"] and data["task_id"] == "http-dst"
    assert (proj.queue_dir / "http-dst.yaml").is_file()
    # Clone syncs into the DB (same as MCP clone_task).
    from tqdaemon.db import get_task

    row = get_task(hdb, "demo", "http-dst")
    assert row is not None and int(row["priority"] or 0) == 55
