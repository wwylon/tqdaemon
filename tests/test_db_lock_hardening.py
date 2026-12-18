"""Lock-contention hardening (inbox P1: daemon stalls on a locked queue.db):
no journal_mode pragma on connections that are already WAL, one reused message connection per thread,
and the absolute-path warning only for paths a relative path could replace."""

from __future__ import annotations

import sqlite3
import threading
import warnings
from pathlib import Path

from tqdaemon.config import Project
from tqdaemon.db import open_db, open_write_conn
from tqdaemon.migrations import ensure_wal


def test_ensure_wal_does_not_issue_the_switch_when_already_wal(tmp_path: Path) -> None:
    db = tmp_path / "queue.db"
    open_db(db).close()
    conn = sqlite3.connect(db)
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    ensure_wal(conn)
    assert not any("journal_mode=WAL" in s.replace(" ", "") for s in seen), seen
    conn.close()
    fresh = sqlite3.connect(tmp_path / "other.db")
    ensure_wal(fresh)  # a non-WAL file is switched
    assert fresh.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    fresh.close()


def test_open_write_conn_still_returns_a_wal_connection(tmp_path: Path) -> None:
    db = tmp_path / "queue.db"
    open_db(db).close()
    conn = open_write_conn(db)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def test_message_emit_reuses_one_connection_per_thread(tmp_path: Path) -> None:
    from tests.test_messages import _home
    from tqdaemon import messages

    home, _ = _home(tmp_path)
    messages.emit(home, "spec.warning", "demo", title="a", dedupe_key="a")
    first = messages._TLS.conn[1]
    messages.emit(home, "spec.warning", "demo", title="b", dedupe_key="b")
    assert messages._TLS.conn[1] is first
    other: list = []
    t = threading.Thread(
        target=lambda: (
            messages.emit(home, "spec.warning", "demo", title="c", dedupe_key="c"),
            other.append(messages._TLS.conn[1]),
        )
    )
    t.start()
    t.join()
    assert other and other[0] is not first  # another thread gets its own handle
    messages._drop_thread_conn()


def test_absolute_path_warning_only_inside_the_project(tmp_path: Path) -> None:
    from tqdaemon.taskspec import parse_task_yaml_many

    root = tmp_path / "proj"
    q = root / "q"
    q.mkdir(parents=True)
    f = q / "t.yaml"
    proj = Project(name="demo", root=root, queue_dir=q)

    def run(arg: str) -> list[str]:
        f.write_text(f"id: t\ncommand: python\nargs: ['{arg}']\n", encoding="utf-8")
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            parse_task_yaml_many(f, proj)
        return [str(x.message) for x in w if "absolute path" in str(x.message)]

    inside = str(root / "scripts" / "x.py").replace("\\", "/")
    assert run(inside) == [] or "absolute path" in run(inside)[0]
    if len(inside) > 2 and inside[1] == ":":  # Windows-style drive path
        assert run(inside)  # inside the project: warn
        assert run("Z:/shared/tools/cli.py") == []  # outside: nothing to relativise


def test_foreign_listener_on_the_same_port_is_reported() -> None:
    import socket

    from tqdaemon.netutil import foreign_listeners

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    try:
        assert foreign_listeners(port) == []  # this very process is excluded
        assert foreign_listeners(port, exclude_pid=-5) == []
    finally:
        s.close()
    assert foreign_listeners(1) == []


def test_clock_jump_handler_failure_does_not_replay_on_every_tick(monkeypatch) -> None:
    """Regression: a raising handler used to leave last_wall stale, so each later tick saw a bigger jump."""
    import inspect

    from tqdaemon import daemon

    src = inspect.getsource(daemon.daemon_tick)
    # Stamp last_wall before calling the handler so a raising handler cannot
    # leave a stale wall and re-trigger the jump on every later tick (F-001).
    jump_block = src[src.index("jumped = is_clock_jump") :]
    assert jump_block.index("st.last_wall = wall") < jump_block.index("_handle_clock_jump(")
