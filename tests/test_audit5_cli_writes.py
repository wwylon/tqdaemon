"""F-387: worker admin writes refuse a direct SQLite write while TQ_MASTER is set / a daemon runs."""

from __future__ import annotations

from pathlib import Path

from tqdaemon._cli_helpers import EXIT_UNREACHABLE
from tqdaemon._cli_worker import cmd_worker_remove, cmd_worker_set_trust
from tqdaemon.db import open_db


def test_worker_admin_writes_refused_with_tq_master(tmp_path: Path, monkeypatch) -> None:
    open_db(tmp_path / "queue.db").close()
    monkeypatch.setenv("TQ_MASTER", "http://127.0.0.1:1")
    assert cmd_worker_remove(tmp_path, "w1") == EXIT_UNREACHABLE
    assert cmd_worker_set_trust(tmp_path, "w1", "lab") == EXIT_UNREACHABLE
