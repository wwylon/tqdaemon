"""``tq run --follow`` follows the queued task; a command's own flag is left alone."""

from __future__ import annotations

from pathlib import Path

import pytest

from tqdaemon import _cli_run, _cli_task, master_client


@pytest.mark.parametrize(
    ("argv", "followed", "command"),
    [
        (["--follow", "--project", "p", "--", "echo", "hi"], True, ["echo", "hi"]),
        (["--project", "p", "--", "tail", "--follow", "x"], False, ["tail", "--follow", "x"]),
    ],
)
def test_follow_flag(tmp_path: Path, monkeypatch, argv, followed, command) -> None:
    sent: dict = {}
    calls: list[str] = []

    def fake_master(_home, _method, _path, *, body, **_kw):
        sent.update(body)
        return {"ok": True, "task_ids": ["t1"]}

    monkeypatch.setattr(master_client, "via_master", fake_master)
    monkeypatch.setattr(_cli_task, "follow_log", lambda _home, key: calls.append(key) or 1)
    rc = _cli_run.cmd_run(tmp_path, argv)
    assert (rc, calls) == ((1, ["p/t1"]) if followed else (0, []))
    assert f"command: {command[0]}" in sent["yaml_text"]
    assert all(a in sent["yaml_text"] for a in command[1:])
