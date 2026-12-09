"""Stop choice uses restartability, checkpoints and expected duration (2026-12-05)."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

from tests.helpers.rows import add_task
from tqdaemon import victim
from tqdaemon._db_tasks import upsert_task
from tqdaemon.config import Project
from tqdaemon.db import open_db
from tqdaemon.runner import ActiveRun
from tqdaemon.taskspec import parse_task_yaml


def _run(elapsed: float, ckpt: float | None = None):
    return SimpleNamespace(elapsed_sec=lambda: elapsed, progress_pct=None, last_checkpoint_at=ckpt)


def test_checkpointable_counts_as_restartable(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    add_task(db, task_id="plain")
    add_task(db, task_id="ckpt")
    db.execute("UPDATE tasks SET execution_semantics='checkpointable' WHERE task_id='ckpt'")
    chosen, _ = victim.pick_victim(db, [(("p", "plain"), _run(60)), (("p", "ckpt"), _run(60))], resource="none")
    assert chosen == ("p", "ckpt")


def test_recent_checkpoint_makes_a_long_run_cheap(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    add_task(db, task_id="old")
    add_task(db, task_id="young")
    cands = [(("p", "old"), _run(3 * 3600, ckpt=time.time() - 30)), (("p", "young"), _run(1800))]
    chosen, _ = victim.pick_victim(db, cands, resource="none")
    assert chosen == ("p", "old")


def test_nearly_finished_task_is_kept(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    add_task(db, task_id="ending")
    add_task(db, task_id="long")
    db.execute("UPDATE tasks SET predicted_duration_sec = 1000 WHERE task_id='ending'")
    db.execute("UPDATE tasks SET predicted_duration_sec = 90000 WHERE task_id='long'")
    chosen, _ = victim.pick_victim(db, [(("p", "ending"), _run(950)), (("p", "long"), _run(950))], resource="none")
    assert chosen == ("p", "long")


def test_expected_duration_seeds_prediction_until_history(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    proj = Project(name="p", root=tmp_path, queue_dir=tmp_path)
    y = tmp_path / "t.yaml"

    def sync(v: int) -> tuple:
        y.write_text(f"task_id: t\ncommand: python\nexpected_duration_sec: {v}\n", encoding="utf-8")
        upsert_task(db, parse_task_yaml(y, proj))
        return tuple(db.execute("SELECT expected_duration_sec, predicted_duration_sec FROM tasks").fetchone())

    assert sync(600) == (600, 600.0)
    assert sync(900) == (900, 900.0)
    db.execute("UPDATE tasks SET predicted_duration_sec = 42")  # history arrived
    assert sync(1200) == (1200, 42.0)


def test_runner_notes_checkpoint_line() -> None:
    run = ActiveRun.__new__(ActiveRun)
    run.last_checkpoint_at = None
    run.progress_pct = None
    run.log_counts = {}
    run.run_id = 0  # a checkpoint line flushes metrics; no run row to write here
    run._write_log_line = lambda _line: None
    run._handle_output_line("TQ_CHECKPOINT", stamped=False)
    assert run.last_checkpoint_at is not None and abs(run.last_checkpoint_at - time.time()) < 5


def test_python_client_announces_checkpoint(tmp_path: Path, capsys) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("tq_client", Path("clients/python/tq_client.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.save_checkpoint(tmp_path / "c.json", {"step": 1})
    assert "TQ_CHECKPOINT" in capsys.readouterr().out
