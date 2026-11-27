"""F-343: MCP tools match the HTTP routes (bounds, no host paths, ack through the master)."""

from __future__ import annotations

from pathlib import Path

from tqdaemon import mcp_server
from tqdaemon.db import open_db


def _home_with_run(tmp_path: Path):
    db = open_db(tmp_path / "queue.db")
    log = tmp_path / "logs" / "p" / "t.log"
    log.parent.mkdir(parents=True)
    log.write_text("hello\n", encoding="utf-8")
    db.execute(
        "INSERT INTO tasks (project, task_id, command, status, enqueued_at, updated_at, started_by) "
        "VALUES ('p','t','x','completed','x','x','alice')"
    )
    db.execute(
        "INSERT INTO runs (project, task_id, status, started_at, finished_at, log_path) "
        "VALUES ('p','t','completed','x','y',?)",
        (str(log),),
    )
    db.commit()
    db.close()
    return tmp_path


def test_log_tail_returns_the_file_name_not_the_host_path(tmp_path: Path) -> None:
    home = _home_with_run(tmp_path)
    out = mcp_server._log_tail(home, {"project": "p", "task_id": "t"})
    assert out["log_path"] == "t.log" and str(tmp_path) not in out["log_path"]


def test_my_tasks_is_bounded_and_reports_truncation(tmp_path: Path) -> None:
    home = _home_with_run(tmp_path)
    db = open_db(home / "queue.db")
    for i in range(5):
        db.execute(
            "INSERT INTO tasks (project, task_id, command, status, enqueued_at, updated_at, started_by) "
            "VALUES ('p',?,'x','completed','x','x','alice')",
            (f"t{i}",),
        )
    db.commit()
    db.close()
    out = mcp_server._my_tasks(home, {"operator": "alice", "limit": 2})
    assert out["count"] == 2 and out["total"] == 6 and out["truncated"] is True
    assert mcp_server._my_tasks(home, {"operator": "alice"})["truncated"] is False


def test_report_days_are_clamped(tmp_path: Path, monkeypatch) -> None:
    home = _home_with_run(tmp_path)
    seen = {}
    import tqdaemon.reports as reports

    monkeypatch.setattr(reports, "build_report", lambda conn, project=None, days=7: seen.update(days=days) or {})
    mcp_server._report(home, {"days": 100000})
    assert seen["days"] == 366
    mcp_server._report(home, {"days": -5})
    assert seen["days"] == 1


def test_ack_goes_through_the_master_when_it_is_up(tmp_path: Path, monkeypatch) -> None:
    import tqdaemon.master_client as mc

    calls = []
    monkeypatch.setattr(mc, "via_master", lambda home, method, path, **k: calls.append((method, path)) or {"ok": True})
    out = mcp_server._ack_message(tmp_path, {"id": 7})
    assert out == {"ok": True, "id": 7} and calls == [("POST", "/api/messages/7/ack")]


def test_ack_falls_back_to_sqlite_only_when_offline(tmp_path: Path, monkeypatch) -> None:
    import tqdaemon.master_client as mc

    open_db(tmp_path / "queue.db").close()
    monkeypatch.setattr(mc, "via_master", lambda *a, **k: None)
    out = mcp_server._ack_message(tmp_path, {"id": 12345})
    assert out["ok"] is False and out["id"] == 12345  # no such message, but it reached the local DB path
