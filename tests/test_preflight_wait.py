"""A missing command or required path keeps the task queued with a block code (no failed run)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers.rows import add_task
from tqdaemon import errors as tqerr
from tqdaemon import scheduler
from tqdaemon.db import open_db


def _start(db, tmp_path: Path, monkeypatch, err: str):
    class _Run:
        def __init__(self, **_kw) -> None:
            self.adoptable = False

        def start(self, use_resume: bool = False) -> str:
            return err

    monkeypatch.setattr(scheduler, "ActiveRun", _Run)
    row = db.execute("SELECT * FROM tasks WHERE task_id = 't'").fetchone()
    proj = SimpleNamespace(root=tmp_path)
    return scheduler._start_local_run(db, tmp_path, proj, row, ("p", "t"), False, 0.0)


@pytest.mark.parametrize(
    ("err", "code"),
    [
        ("command not found: D:/x/arena.exe", tqerr.BLOCK_COMMAND_MISSING),
        ("missing required path: D:/x/w.bin", tqerr.BLOCK_REQUIRES_PATHS),
    ],
)
def test_missing_file_waits(tmp_path: Path, monkeypatch, err: str, code: str) -> None:
    db = open_db(tmp_path / "queue.db")
    add_task(db, task_id="t", status="queued")
    assert _start(db, tmp_path, monkeypatch, err) is None
    status, last, reason = db.execute("SELECT status, last_error_code, block_reason FROM tasks").fetchone()
    assert (status, last, reason) == ("queued", code, err)
    assert tqerr.block_kind(code) == "resources"
    db.close()


def test_other_preflight_error_still_fails(tmp_path: Path, monkeypatch) -> None:
    db = open_db(tmp_path / "queue.db")
    add_task(db, task_id="t", status="queued")
    assert _start(db, tmp_path, monkeypatch, "bad args_override") is None
    status, last = db.execute("SELECT status, last_error_code FROM tasks").fetchone()
    assert (status, last) == ("failed", tqerr.RUN_PREFLIGHT)
    db.close()
