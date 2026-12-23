"""What cache: content looks at, and when (deep review 2026-12-22, B8)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers.rows import add_run, add_task
from tqdaemon import content_cache, scheduler
from tqdaemon.content_cache import compute_content_fingerprint, fingerprint_before_start
from tqdaemon.db import open_db


def _row(tmp_path: Path, **cols):
    conn = open_db(tmp_path / "q.db")
    add_task(conn, "p", "t", idempotent=1, content_cache=1, **cols)
    return conn, conn.execute("SELECT * FROM tasks WHERE task_id = 't'").fetchone()


def test_a_directory_counts_by_its_files(tmp_path: Path) -> None:
    data = tmp_path / "data" / "sub"
    data.mkdir(parents=True)
    (data / "a.txt").write_text("1", encoding="utf-8")
    _, row = _row(tmp_path, requires_paths=json.dumps(["data"]))
    seen = [compute_content_fingerprint(tmp_path, row)]
    assert compute_content_fingerprint(tmp_path, row) == seen[0]
    (data / "a.txt").write_text("22", encoding="utf-8")
    seen.append(compute_content_fingerprint(tmp_path, row))
    (data / "b.txt").write_text("", encoding="utf-8")
    seen.append(compute_content_fingerprint(tmp_path, row))
    (data / "b.txt").unlink()
    (data / "a.txt").unlink()
    seen.append(compute_content_fingerprint(tmp_path, row))
    assert len(set(seen)) == 4


def test_env_and_the_tail_of_a_large_file_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(content_cache, "FULL_HASH_BYTES", 4)
    big = tmp_path / "big.bin"
    big.write_bytes(b"aaaaX")
    conn, row = _row(tmp_path, requires_paths=json.dumps(["big.bin"]), env=json.dumps({"MODE": "1"}))
    first = compute_content_fingerprint(tmp_path, row)
    big.write_bytes(b"aaaaY")
    os.utime(big, (1, 1))
    tail = compute_content_fingerprint(tmp_path, row)
    conn.execute("UPDATE tasks SET env = ?", (json.dumps({"MODE": "2"}),))
    env = compute_content_fingerprint(tmp_path, conn.execute("SELECT * FROM tasks").fetchone())
    assert len({first, tail, env}) == 3


def test_a_slow_hash_does_not_hold_the_tick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, row = _row(tmp_path)
    go = threading.Event()
    calls: list[int] = []

    def slow(_root, _row):
        calls.append(1)
        go.wait(30)
        return "fp"

    monkeypatch.setattr(content_cache, "compute_content_fingerprint", slow)
    assert fingerprint_before_start(tmp_path, row, wait_sec=0) == (False, None)
    assert fingerprint_before_start(tmp_path, row, wait_sec=0) == (False, None)
    go.set()
    assert fingerprint_before_start(tmp_path, row, wait_sec=30) == (True, "fp")
    assert len(calls) == 1  # asked three times, hashed once
    assert fingerprint_before_start(tmp_path, row, wait_sec=30) == (True, "fp")
    assert len(calls) == 2  # a used result is not used again


class _FakeRun:
    made: list[_FakeRun] = []

    def __init__(self, **kw) -> None:
        self.__dict__.update(kw)
        self.content_fingerprint = None
        _FakeRun.made.append(self)

    def start(self, *, use_resume: bool) -> None:
        return None


def _start(conn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _FakeRun.made = []
    monkeypatch.setattr(scheduler, "ActiveRun", _FakeRun)
    monkeypatch.setattr(content_cache, "HASH_WAIT_SEC", 30.0)
    row = conn.execute("SELECT * FROM tasks WHERE task_id = 't'").fetchone()
    project = SimpleNamespace(name="p", root=tmp_path)
    return scheduler._start_local_run(conn, tmp_path, project, row, ("p", "t"), False, 1.0)


def test_the_run_carries_the_inputs_it_started_from(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "in.txt").write_text("old", encoding="utf-8")
    conn, row = _row(tmp_path, requires_paths=json.dumps(["in.txt"]))
    run = _start(conn, tmp_path, monkeypatch)
    before = compute_content_fingerprint(tmp_path, row)
    (tmp_path / "in.txt").write_text("changed while running", encoding="utf-8")
    assert run.content_fingerprint == before != compute_content_fingerprint(tmp_path, row)


def test_one_off_arguments_leave_no_fingerprint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn, _ = _row(tmp_path, args_override=json.dumps(["--quick"]), cache_bypass=1)
    assert _start(conn, tmp_path, monkeypatch).content_fingerprint is None


def test_a_skipped_run_still_wakes_on_complete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn, row = _row(tmp_path, on_complete=json.dumps(["next"]))
    add_task(conn, "p", "next", status="completed")
    rid = add_run(conn, "p", "t", status="completed", link=False)
    conn.execute(
        "UPDATE runs SET content_fingerprint = ? WHERE run_id = ?", (compute_content_fingerprint(tmp_path, row), rid)
    )
    conn.commit()
    assert _start(conn, tmp_path, monkeypatch) is None and not _FakeRun.made
    status = dict(conn.execute("SELECT task_id, status FROM tasks").fetchall())
    assert status == {"t": "completed", "next": "queued"}
