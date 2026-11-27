"""F-393: submit completes its idempotency key in the same transaction as the task rows."""

from __future__ import annotations

from pathlib import Path

import pytest

from tqdaemon import submit_keys
from tqdaemon.config import Project
from tqdaemon.db import open_db
from tqdaemon.submit import SubmitError, submit_yaml_to_queue


def test_failed_key_completion_rolls_everything_back(tmp_path: Path, monkeypatch) -> None:
    db = open_db(tmp_path / "q.db")
    q = tmp_path / "q"
    q.mkdir()
    proj = Project(name="p", root=tmp_path, queue_dir=q)

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(submit_keys, "complete", boom)
    with pytest.raises(SubmitError):
        submit_yaml_to_queue(db, proj, "task_id: t\ncommand: python\n", client_key="k-1")
    assert db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    assert list(q.glob("*.yaml")) == []
    assert db.execute("SELECT COUNT(*) FROM submit_keys").fetchone()[0] == 0  # released, retry starts clean
