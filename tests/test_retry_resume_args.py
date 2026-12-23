"""Which argument list a retry uses, and how early the GPU checks may speak."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from tests.helpers.rows import add_run, add_task
from tests.test_daemon_tick_helpers import HbRun
from tqdaemon import cli, daemon
from tqdaemon._cli_task import cmd_retry
from tqdaemon.db import get_task, open_db
from tqdaemon.fencing import continues_from_checkpoint


@pytest.mark.parametrize(
    "semantics,last,resumes",
    [
        ("non_idempotent", "interrupted", True),
        ("idempotent", "suspended", True),
        ("idempotent", "stopped", True),
        ("checkpointable", "failed", True),
        ("idempotent", "failed", False),
        ("non_idempotent", "failed", False),
        ("checkpointable", "completed", False),
        ("checkpointable", None, False),
    ],
)
def test_when_the_next_start_continues(semantics: str, last: str | None, resumes: bool) -> None:
    assert continues_from_checkpoint({"execution_semantics": semantics}, last) is resumes


@pytest.mark.parametrize(
    "fresh,said,override",
    [(False, "continues from its checkpoint", None), (True, "starts over", ["t.py", "--n", "5"])],
)
def test_tq_retry_says_what_it_will_do(tmp_path: Path, monkeypatch, capsys, fresh, said, override) -> None:
    monkeypatch.setattr("tqdaemon.master_client.via_master", lambda *a, **k: None)
    monkeypatch.setattr("tqdaemon._cli_helpers._daemon_running", lambda home: None)
    db = open_db(tmp_path / "queue.db")
    args = ["t.py", "--n", "5"]
    add_task(db, "p", "t", status="failed", execution_semantics="checkpointable", args=json.dumps(args))
    db.execute("UPDATE tasks SET resume_args = ?", (json.dumps([*args, "--resume"]),))
    add_run(db, "p", "t", status="failed")
    db.commit()
    assert cmd_retry(tmp_path, "p/t", fresh=fresh) == 0
    assert said in capsys.readouterr().out
    row = get_task(db, "p", "t")
    assert row["status"] == "queued"
    assert (json.loads(row["args_override"]) if row["args_override"] else None) == override
    db.close()


def test_wsl_started_by_the_task_is_recognised(monkeypatch) -> None:
    import psutil

    child = type("P", (), {"name": lambda self: "wsl.exe"})()
    run = type("R", (), {"task_row": {"command": sys.executable}, "proc": type("Q", (), {"pid": os.getpid()})()})()
    monkeypatch.setattr(psutil.Process, "children", lambda self, recursive=False: [child])
    assert daemon._uses_wsl(run) is True
    monkeypatch.setattr(psutil.Process, "children", lambda self, recursive=False: [])
    assert daemon._uses_wsl(run) is False


def test_fresh_is_for_one_task(tmp_path: Path, capsys) -> None:
    for rest in (["p/a", "p/b", "--fresh"], ["p/a", "--fresh", "--downstream"], ["--project", "p", "--fresh"]):
        assert cli._cmd_retry(tmp_path, rest) == 1
        assert "one task" in capsys.readouterr().out


@pytest.mark.parametrize(
    "elapsed,command,warned",
    [(10.0, "python", False), (590.0, "python", False), (610.0, "python", True), (610.0, "wsl", False)],
)
def test_gpu_warning_waits_for_the_model_to_load(monkeypatch, elapsed: float, command: str, warned: bool) -> None:
    sent = []
    monkeypatch.setattr(daemon, "_note_block", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_gpu_message", lambda *a, **k: sent.append(a[4]))
    run = HbRun(idle=1.0)
    run.task_row = {"command": command, "resources": json.dumps({"gpu_vram_gib": 2.0})}
    run.peak_vram_gib = 0.0
    run.gpu_util_ema = None
    monkeypatch.setattr(run, "elapsed_sec", lambda: elapsed)
    daemon._heartbeat_and_sanity(object(), None, {"settle_window_sec": 0}, {("p", "t"): run}, 600.0, set())
    assert sent == (["run.gpu_unused"] if warned else [])


@pytest.mark.parametrize("vram,warned", [(0.15, False), (2.0, True)])
def test_idle_gpu_is_not_reported_for_a_tiny_model(monkeypatch, vram: float, warned: bool) -> None:
    sent = []
    monkeypatch.setattr(daemon, "_note_block", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_gpu_message", lambda *a, **k: sent.append(a[4]))
    run = HbRun(idle=1.0)
    run.task_row = {"command": "python", "resources": json.dumps({"gpu_vram_gib": 2.0})}
    run.peak_vram_gib = vram
    run.gpu_util_ema = 2.0
    run._gpu_util_samples = 5
    monkeypatch.setattr(run, "elapsed_sec", lambda: 700.0)
    daemon._heartbeat_and_sanity(object(), None, {"settle_window_sec": 0}, {("p", "t"): run}, 600.0, set())
    assert sent == (["run.gpu_low_util"] if warned else [])


def test_logs_says_when_the_log_is_empty(tmp_path: Path, capsys) -> None:
    from tqdaemon._cli_task import cmd_logs
    from tqdaemon.db import open_db

    log = tmp_path / "a.log"
    log.write_text("")
    db = open_db(tmp_path / "queue.db")
    db.execute(
        "INSERT INTO runs(project, task_id, status, started_at, log_path) VALUES('p','a','failed','2026-12-22T00:00:00',?)",
        (str(log),),
    )
    db.commit()
    db.close()
    assert cmd_logs(tmp_path, "p/a") == 0
    out = capsys.readouterr()
    assert out.out == "" and "is empty" in out.err
