"""tq explain <error_code|project/task> (M7 / C-004 + task RCA)."""

from __future__ import annotations

from pathlib import Path

from tqdaemon.cli import _cmd_explain
from tqdaemon.config import DEFAULT_QUEUE_DIR, Project
from tqdaemon.db import open_db
from tqdaemon.submit import submit_yaml_to_queue


def test_explain_known_code(tmp_path: Path, capsys) -> None:
    rc = _cmd_explain(tmp_path, ["tq.block.deps"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "tq.block.deps:" in out
    assert "Dependency" in out


def test_explain_unknown_code(tmp_path: Path, capsys) -> None:
    rc = _cmd_explain(tmp_path, ["tq.not.a.real.code"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "unknown" in err.lower()


def test_explain_json(tmp_path: Path, capsys) -> None:
    rc = _cmd_explain(tmp_path, ["tq.run.cap", "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    assert '"code": "tq.run.cap"' in out or '"code":"tq.run.cap"' in out
    assert "known" in out


def test_explain_task_key(tmp_path: Path, capsys) -> None:
    home = tmp_path / "home"
    root = tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    home.mkdir()
    db = open_db(home / "queue.db")
    proj = Project(name="p", root=root, queue_dir=q)
    submit_yaml_to_queue(
        db,
        proj,
        "task_id: t1\ncommand: python\nargs: [-c, '1']\nenabled: true\nresources:\n  ram_gib: 0.25\n",
        filename="t1.yaml",
        via="test",
    )
    db.close()
    rc = _cmd_explain(home, ["p/t1"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "p/t1:" in out


def test_explain_task_json(tmp_path: Path, capsys) -> None:
    home = tmp_path / "home"
    root = tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    home.mkdir()
    db = open_db(home / "queue.db")
    proj = Project(name="p", root=root, queue_dir=q)
    submit_yaml_to_queue(
        db,
        proj,
        "task_id: t2\ncommand: python\nenabled: true\n",
        filename="t2.yaml",
        via="test",
    )
    db.close()
    rc = _cmd_explain(home, ["p/t2", "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    assert '"kind": "task"' in out or '"kind":"task"' in out
    assert "why" in out
