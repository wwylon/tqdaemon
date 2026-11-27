"""F-344: CLI commands do not write SQLite next to a live master and report an unreachable one honestly."""

from __future__ import annotations

from pathlib import Path

import tqdaemon._cli_task as cli_task
from tqdaemon.db import open_db


def _running(tmp_path: Path):
    db = open_db(tmp_path / "queue.db")
    db.execute(
        "INSERT INTO tasks (project, task_id, command, status, enqueued_at, updated_at) "
        "VALUES ('p','a','x','running','x','x')"
    )
    db.commit()
    db.close()


def test_stop_project_reports_an_unreachable_master_instead_of_exit_zero(tmp_path: Path, monkeypatch, capsys) -> None:
    _running(tmp_path)
    import tqdaemon.master_client as mc

    monkeypatch.setattr(
        mc, "via_master", lambda *a, **k: {"ok": False, "unreachable": True, "error": "master did not answer"}
    )
    assert cli_task.cmd_stop_project(tmp_path, "p") == cli_task.EXIT_UNREACHABLE
    assert "did not answer" in capsys.readouterr().err


def test_stop_project_exits_nonzero_when_a_stop_is_refused(tmp_path: Path, monkeypatch) -> None:
    _running(tmp_path)
    import tqdaemon.master_client as mc

    monkeypatch.setattr(mc, "via_master", lambda *a, **k: {"ok": False, "error": "owned by someone else"})
    assert cli_task.cmd_stop_project(tmp_path, "p") == 1


def test_stop_project_success_is_zero(tmp_path: Path, monkeypatch) -> None:
    _running(tmp_path)
    import tqdaemon.master_client as mc

    monkeypatch.setattr(mc, "via_master", lambda *a, **k: {"ok": True})
    assert cli_task.cmd_stop_project(tmp_path, "p") == 0


def test_messages_usage_errors_exit_2(capsys) -> None:
    from tqdaemon._cli_messages import cmd_messages

    assert cmd_messages(Path("."), []) == 2
    assert cmd_messages(Path("."), ["ack"]) == 2  # missing id
    assert cmd_messages(Path("."), ["list", "--bogus"]) == 2  # unknown flag is a usage error
    assert cmd_messages(Path("."), ["broadcast", "no.such.kind", "--title", "t"]) == 2


def test_messages_ack_uses_the_master_and_reports_unreachable(tmp_path: Path, monkeypatch, capsys) -> None:
    import tqdaemon.master_client as mc
    from tqdaemon._cli_messages import cmd_messages

    calls = []
    monkeypatch.setattr(mc, "via_master", lambda home, m, path, **k: calls.append(path) or {"ok": True})
    assert cmd_messages(tmp_path, ["ack", "5"]) == 0 and calls == ["/api/messages/5/ack"]
    monkeypatch.setattr(mc, "via_master", lambda *a, **k: {"ok": False, "unreachable": True, "error": "busy"})
    assert cmd_messages(tmp_path, ["ack", "5"]) == 3  # EXIT_UNREACHABLE
