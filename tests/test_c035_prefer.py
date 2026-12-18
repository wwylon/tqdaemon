"""C-035: prefer: local|remote|any fills dispatch when omitted."""

from pathlib import Path

import pytest

from tqdaemon.config import Project
from tqdaemon.taskspec import parse_task_yaml


def _proj(tmp_path: Path) -> Project:
    root = tmp_path / "p"
    q = root / "experiments" / "operator_queue"
    q.mkdir(parents=True)
    return Project(name="p", root=root, queue_dir=q)


def test_prefer_sets_dispatch_when_omitted(tmp_path: Path) -> None:
    proj = _proj(tmp_path)
    path = proj.queue_dir / "t.yaml"
    path.write_text(
        "task_id: t\ncommand: true\nprefer: remote\nresources:\n  ram_gib: 1\n",
        encoding="utf-8",
    )
    task = parse_task_yaml(path, proj)
    assert task.dispatch == "remote"


def test_prefer_invalid_rejected(tmp_path: Path) -> None:
    proj = _proj(tmp_path)
    path = proj.queue_dir / "t.yaml"
    path.write_text("task_id: t\ncommand: true\nprefer: cloud\n", encoding="utf-8")
    with pytest.raises(ValueError, match="prefer"):
        parse_task_yaml(path, proj)


def test_explicit_dispatch_wins_over_prefer(tmp_path: Path) -> None:
    proj = _proj(tmp_path)
    path = proj.queue_dir / "t.yaml"
    path.write_text(
        "task_id: t\ncommand: true\ndispatch: local\nprefer: remote\nresources:\n  ram_gib: 1\n",
        encoding="utf-8",
    )
    task = parse_task_yaml(path, proj)
    assert task.dispatch == "local"
