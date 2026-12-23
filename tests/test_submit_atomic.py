"""F-321: submit is one transaction, restores the file on failure and honours the queue cap."""

from __future__ import annotations

from pathlib import Path

import pytest

import tqdaemon._db_tasks as dbt
from tqdaemon.config import DEFAULT_QUEUE_DIR, load_projects
from tqdaemon.db import open_db, set_config
from tqdaemon.submit import SubmitError, submit_yaml_to_queue

MATRIX = "task_id: a\ncommand: python\n---\ntask_id: b\ncommand: python\n"


@pytest.fixture
def env(tmp_path: Path):
    home = tmp_path / "home"
    root = tmp_path / "proj"
    (root / DEFAULT_QUEUE_DIR).mkdir(parents=True)
    home.mkdir()
    (home / "projects.yaml").write_text(f"projects:\n  p:\n    root: {root.as_posix()}\n", encoding="utf-8")
    db = open_db(home / "queue.db")
    yield db, load_projects(home)["p"], root / DEFAULT_QUEUE_DIR
    db.close()


def test_partial_registration_is_rolled_back_and_file_removed(env, monkeypatch) -> None:
    db, proj, qdir = env
    real = dbt._upsert_task_no_commit
    calls = {"n": 0}

    def second_fails(conn, task):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("boom")
        return real(conn, task)

    monkeypatch.setattr(dbt, "_upsert_task_no_commit", second_fails)
    with pytest.raises(SubmitError):
        submit_yaml_to_queue(db, proj, MATRIX, filename="m.yaml", client_key="k1")
    assert db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0  # first task not left behind
    assert not (qdir / "m.yaml").exists()  # no orphan file for a later sync
    monkeypatch.setattr(dbt, "_upsert_task_no_commit", real)
    out = submit_yaml_to_queue(db, proj, MATRIX, filename="m.yaml", client_key="k1")  # key was released: retry works
    assert out["task_ids"] == ["a", "b"]


def test_overwrite_failure_restores_the_previous_file(env, monkeypatch) -> None:
    db, proj, qdir = env
    submit_yaml_to_queue(db, proj, "task_id: a\ncommand: python\n", filename="a.yaml")
    original = (qdir / "a.yaml").read_text(encoding="utf-8")

    def always_fails(conn, task):
        raise RuntimeError("boom")

    monkeypatch.setattr(dbt, "_upsert_task_no_commit", always_fails)
    with pytest.raises(SubmitError):
        submit_yaml_to_queue(db, proj, "task_id: a\ncommand: python\nargs: [x]\n", filename="a.yaml")
    assert (qdir / "a.yaml").read_text(encoding="utf-8") == original


def test_submit_honours_the_queue_cap(env) -> None:
    db, proj, qdir = env
    set_config(db, "max_queued_tasks_per_project", 1)
    submit_yaml_to_queue(db, proj, "task_id: a\ncommand: python\n", filename="a.yaml")
    with pytest.raises(SubmitError, match="max_queued_tasks_per_project") as ei:
        submit_yaml_to_queue(db, proj, "task_id: b\ncommand: python\n", filename="b.yaml")
    assert ei.value.status == 409
    assert not (qdir / "b.yaml").exists()
    # re-submitting an existing task does not count as new
    submit_yaml_to_queue(db, proj, "task_id: a\ncommand: python\nargs: [x]\n", filename="a.yaml")


@pytest.mark.parametrize("nl", [b"\n", b"\r\n"])
def test_submit_keeps_the_line_endings_of_the_file(env, nl: bytes) -> None:
    db, proj, qdir = env
    path = qdir / "a.yaml"
    before = b"task_id: a" + nl + b"command: python" + nl
    path.write_bytes(before)
    submit_yaml_to_queue(db, proj, path.read_text(encoding="utf-8"), filename="a.yaml")
    assert path.read_bytes() == before
    submit_yaml_to_queue(db, proj, MATRIX, filename="a.yaml")
    assert path.read_bytes() == MATRIX.encode().replace(b"\n", nl)
