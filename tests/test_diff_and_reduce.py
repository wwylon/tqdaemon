"""``tq diff`` covers code, arguments and metrics; ``matrix.reduce`` adds a final step."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tqdaemon.config import Project
from tqdaemon.db import open_db
from tqdaemon.run_diff import diff_runs, last_two_runs
from tqdaemon.taskspec import parse_task_yaml_many


def test_diff_includes_metrics_and_git_state(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    for loss, commit in ((0.5, "a"), (0.25, "b")):
        db.execute(
            "INSERT INTO runs (project, task_id, started_at, status, metrics_json, git_state) "
            "VALUES ('p', 't', '2026-01-01', 'completed', ?, ?)",
            (json.dumps({"loss": loss, "_series": {}, "log": {"errors": 1}}), commit),
        )
    db.commit()
    assert last_two_runs(db, "p", "t") == (1, 2)
    changes = {c["field"]: c for c in diff_runs(db, 1, 2)["changes"]}
    assert changes["metric.loss"]["delta"] == -0.25
    assert set(changes) == {"metric.loss", "git_state"}
    with pytest.raises(LookupError):
        last_two_runs(db, "p", "none")
    db.close()


def test_matrix_reduce(tmp_path: Path) -> None:
    path = tmp_path / "m.yaml"
    path.write_text(
        "task_id: m\ncommand: python\nargs: [train.py]\nmatrix:\n  seed: [0, 1]\n"
        "  reduce: {command: python, args: [summary.py]}\n",
        encoding="utf-8",
    )
    project = Project(name="p", root=tmp_path, queue_dir=tmp_path)
    tasks = parse_task_yaml_many(path, project)
    assert [t.task_id for t in tasks] == ["m_seed0", "m_seed1", "m_reduce"]
    assert tasks[-1].args == ("summary.py",)
    assert [str(d) for d in tasks[-1].depends_on] == ["m_seed0", "m_seed1"]
    path.write_text("task_id: m\ncommand: python\nmatrix:\n  seed: [0]\n  reduce: {args: [x]}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="reduce"):
        parse_task_yaml_many(path, project)
