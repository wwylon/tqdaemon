"""HTTP paths answer from memory on a loaded host: no process walk, no file read, no table scan per request."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from tests.helpers.rows import add_task
from tqdaemon import health, queries, resources
from tqdaemon.db import open_db


@pytest.fixture
def ws(monkeypatch):
    calls: list[int] = []

    def scan(*, budget_sec: float):
        calls.append(1)
        return True, 1.0, []

    monkeypatch.setattr(resources, "_scan_working_sets", scan)
    monkeypatch.setattr(resources, "_ws_cache", [None])
    return calls


def test_ram_read_without_scan_never_walks_processes(ws) -> None:
    resources.ram_used_gib(scan=False)
    assert ws == []
    resources.ram_used_gib()  # the tick's read walks and fills the cache
    assert ws == [1]
    assert resources.ram_used_gib(scan=False) <= 1.0  # display path reuses that walk
    assert ws == [1]


def test_a_second_caller_does_not_start_a_parallel_walk(ws, monkeypatch) -> None:
    started, release = threading.Event(), threading.Event()

    def slow(*, budget_sec: float):
        started.set()
        release.wait(10)
        ws.append(1)
        return True, 1.0, []

    monkeypatch.setattr(resources, "_scan_working_sets", slow)
    t = threading.Thread(target=resources.ram_used_gib)
    t.start()
    assert started.wait(10)
    resources.ram_used_gib()  # returns at once from the (empty) cache instead of walking again
    release.set()
    t.join(10)
    assert ws == [1]


def test_ack_is_read_once_and_own_writes_show_at_once(tmp_path: Path, monkeypatch) -> None:
    reads: list[int] = []
    real = Path.read_text

    def counting(self, *a, **kw):
        reads.append(1)
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", counting)
    assert health.read_ack(tmp_path) is None
    assert health.read_ack(tmp_path) is None and len(reads) == 1
    at = health.write_ack(tmp_path, "op")
    assert health.read_ack(tmp_path) == at and len(reads) == 1


def test_tasks_cached_recomputes_only_after_a_commit(tmp_path: Path) -> None:
    db = tmp_path / "q.db"
    w = open_db(db)
    add_task(w, "p", "a")
    w.commit()
    r = sqlite3.connect(db)
    n = [0]

    def compute():
        n[0] += 1
        return r.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]

    assert queries.tasks_cached(r, "t", None, compute) == 1
    assert queries.tasks_cached(r, "t", None, compute) == 1 and n[0] == 1
    add_task(w, "p", "b")
    w.commit()
    assert queries.tasks_cached(r, "t", None, compute) == 2 and n[0] == 2
    r.close()
    w.close()
