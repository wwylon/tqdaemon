"""Per-task ``cpu_priority`` YAML field."""

from pathlib import Path

import pytest

from tqdaemon.config import Project
from tqdaemon.runner import ActiveRun
from tqdaemon.taskspec import parse_task_yaml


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
