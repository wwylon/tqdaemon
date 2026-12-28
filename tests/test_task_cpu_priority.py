"""Per-task ``cpu_priority`` YAML field."""

from pathlib import Path

import pytest

from tqdaemon.config import Project
from tqdaemon.runner import ActiveRun
from tqdaemon.taskspec import parse_task_yaml
from tqdaemon.worker_slot import default_cpu_priority


def _parse(tmp_path: Path, extra: str):
    proj = Project(name="proj", root=tmp_path, queue_dir=tmp_path)
    p = tmp_path / "t.yaml"
    p.write_text(f"task_id: t\ncommand: python\n{extra}", encoding="utf-8")
    return parse_task_yaml(p, proj)


def test_field_sets_task_env(tmp_path: Path) -> None:
    assert _parse(tmp_path, "cpu_priority: normal\n").env["TQ_TASK_CPU_PRIORITY"] == "normal"


def test_absent_field_leaves_env_alone(tmp_path: Path) -> None:
    assert "TQ_TASK_CPU_PRIORITY" not in _parse(tmp_path, "").env


def test_bad_value_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cpu_priority"):
        _parse(tmp_path, "cpu_priority: realtime\n")


def test_runner_prefers_task_env(monkeypatch) -> None:
    monkeypatch.delenv("TQ_TASK_CPU_PRIORITY", raising=False)
    run = ActiveRun.__new__(ActiveRun)
    run.conn = None  # config lookup fails -> default
    assert run._task_cpu_priority({"TQ_TASK_CPU_PRIORITY": "normal"}) == "normal"
    assert run._task_cpu_priority({}) == "below_normal"


def test_a_gpu_task_runs_at_normal_unless_its_yaml_says_otherwise(monkeypatch) -> None:
    monkeypatch.delenv("TQ_TASK_CPU_PRIORITY", raising=False)
    run = ActiveRun.__new__(ActiveRun)
    run.conn = None
    run.task_row = {"resources": '{"gpu_vram_gib": 4}'}
    assert run._task_cpu_priority({}) == "normal"
    assert run._task_cpu_priority({"TQ_TASK_CPU_PRIORITY": "idle"}) == "idle"
    run.task_row = {"resources": '{"cpu_cores": 2}'}
    assert run._task_cpu_priority({}) == "below_normal"


@pytest.mark.parametrize(
    ("env", "resources", "want"),
    [
        ({}, '{"gpu_vram_gib": 4}', "normal"),
        ({}, {"gpu_vram_gib": 4}, "normal"),
        ({}, '{"cpu_cores": 2}', "below_normal"),
        ({}, None, "below_normal"),
        ({"TQ_TASK_CPU_PRIORITY": "idle"}, '{"gpu_vram_gib": 4}', "idle"),
    ],
)
def test_a_remote_task_gets_the_same_priority_as_a_local_one(monkeypatch, env, resources, want) -> None:
    monkeypatch.delenv("TQ_TASK_CPU_PRIORITY", raising=False)
    assert default_cpu_priority(env, {"resources": resources}) == want
    run = ActiveRun.__new__(ActiveRun)
    run.conn = None
    run.task_row = {"resources": resources}
    assert run._task_cpu_priority(env) == want


def test_resume_args_that_drop_the_base_args_warn(tmp_path: Path) -> None:
    with pytest.warns(UserWarning, match="does not start with args"):
        _parse(tmp_path, "args: [run, train.py]\nresume_args: ['--resume']\n")


def test_resume_args_repeating_the_base_args_do_not_warn(tmp_path: Path, recwarn) -> None:
    _parse(tmp_path, "args: [run, train.py]\nresume_args: [run, train.py, '--resume']\n")
    assert not [w for w in recwarn if "resume_args" in str(w.message)]


def test_gpu_warnings_reach_the_project_once_per_run(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from tqdaemon.daemon import _gpu_message
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "queue.db")
    run = SimpleNamespace(run_id=7)
    for _ in range(2):
        _gpu_message(db, tmp_path, ("p", "train"), run, "run.gpu_unused", "train uses no GPU", "s", "b")
    rows = db.execute("SELECT kind, project, task_id, count FROM messages").fetchall()
    assert [tuple(r) for r in rows] == [("run.gpu_unused", "p", "train", 2)]
    db.close()
