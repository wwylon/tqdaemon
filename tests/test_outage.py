"""The CLI says when no daemon runs the queue, and `tq wait` does not wait for a dead one."""

from __future__ import annotations

import os
import socket
import sqlite3
import time
from pathlib import Path

import psutil
import pytest

from tests.test_waiting import _mk
from tqdaemon import cli, mcp_server
from tqdaemon import config as tqconfig
from tqdaemon._cli_task import cmd_list, cmd_metrics, cmd_wait
from tqdaemon.db import open_db
from tqdaemon.outage import daemon_down, down_probe
from tqdaemon.waiting import wait_for


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.delenv("TQ_MASTER", raising=False)
    conn = open_db(tqconfig.db_path(tmp_path))
    _mk(conn, "p", "t", status="running")
    conn.close()
    return tmp_path


def _lease(home: Path, *, expires_in: float, pid: int | None = None) -> None:
    conn = open_db(tqconfig.db_path(home))
    conn.execute(
        "INSERT OR REPLACE INTO master_lease (singleton, holder, expires_at, epoch) VALUES (1, ?, ?, 1)",
        (f"{socket.gethostname()}:{pid or os.getpid()}:abc", int(time.time() + expires_in)),
    )
    conn.commit()
    conn.close()


def _dead_pid() -> int:
    return next(p for p in range(999_999, 10_000, -1) if not psutil.pid_exists(p))


def test_live_lease_is_not_down(home: Path, capsys) -> None:
    _lease(home, expires_in=500)
    assert daemon_down(home) is None
    assert cmd_list(home, None) == 0
    assert "WARNING" not in capsys.readouterr().err


def test_dead_holder_is_down_since_the_last_renewal(home: Path) -> None:
    _lease(home, expires_in=tqconfig.MASTER_LEASE_TTL_SEC - 200, pid=_dead_pid())
    down = daemon_down(home)
    assert down is not None and not down.process_alive and down.since is not None
    assert 195 <= time.time() - down.since <= 215
    assert "the daemon is down since" in down.text


def test_live_process_without_the_lease_is_reported_differently(home: Path, monkeypatch) -> None:
    _lease(home, expires_in=-5000)
    monkeypatch.setattr("tqdaemon.outage._daemon_running", lambda _home: 1234)
    down = daemon_down(home)
    assert down is not None and down.process_alive and "does not run the queue" in down.text


def test_remote_master_is_not_judged(home: Path, monkeypatch) -> None:
    monkeypatch.setenv("TQ_MASTER", "http://other:8765")
    assert daemon_down(home) is None


def test_list_why_and_metrics_warn_on_stderr_only(home: Path, capsys) -> None:
    _lease(home, expires_in=-5000, pid=_dead_pid())
    for call in (
        lambda: cmd_list(home, None),
        lambda: cmd_metrics(home, "p/t"),
        lambda: cli._cmd_why(home, ["p/t"]),
    ):
        call()
        out = capsys.readouterr()
        assert "WARNING: the daemon is down since" in out.err and "WARNING" not in out.out
    assert "daemon is down" in mcp_server._why_not_running(home, {"project": "p", "task_id": "t"})["daemon_down"]


def test_wait_ends_at_once_when_the_daemon_is_long_gone(home: Path, capsys) -> None:
    _lease(home, expires_in=-5000, pid=_dead_pid())
    assert cmd_wait(home, ["p/t"], timeout_sec=30) == 4
    assert "Stopped waiting: the daemon is down" in capsys.readouterr().err
    assert cmd_wait(home, ["p/t"], timeout_sec=30, raw_exit=True) == 125


def _wait(home: Path, probe, timeout: float = 600.0) -> dict:
    now = [0.0]
    return wait_for(
        lambda: open_db(tqconfig.db_path(home), migrate=False),
        ["p/t"],
        timeout_sec=timeout,
        sleep=lambda s: now.__setitem__(0, now[0] + s),
        clock=lambda: now[0],
        down=lambda: probe(now[0]),
    )


def test_wait_survives_a_restart_but_not_an_outage(home: Path) -> None:
    restart = _wait(home, lambda t: (0.0, "down") if 100 < t < 140 else None)
    assert restart["timed_out"] and "daemon_down" not in restart
    outage = _wait(home, lambda t: (0.0, "down") if t > 100 else None)
    assert outage["daemon_down"] == "down" and not outage["ok"] and 160 <= outage["waited_sec"] <= 175


def test_wait_reports_a_settled_task_even_without_a_daemon(home: Path) -> None:
    conn = open_db(tqconfig.db_path(home))
    conn.execute("UPDATE tasks SET status='completed'")
    conn.commit()
    conn.close()
    _lease(home, expires_in=-5000, pid=_dead_pid())
    assert cmd_wait(home, ["p/t"], timeout_sec=5) == 0


def test_wait_outlives_an_update_that_raises_the_schema(home: Path) -> None:
    """An open `tq wait` still runs the old code: a newer schema must not end it (it exited 1 = "failed")."""
    probe = down_probe(home)
    conn = sqlite3.connect(home / "queue.db")
    conn.execute("UPDATE config SET value = '9999' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    down = probe()
    assert down is not None and "daemon is down" in down[1]  # and a real outage is still noticed
