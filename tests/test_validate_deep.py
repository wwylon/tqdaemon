"""tq validate --deep: command / dependency / resource / path checks."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from tqdaemon.config import DEFAULT_QUEUE_DIR
from tqdaemon.validate import validate_home


def _home(tmp_path: Path, files: dict[str, str]) -> Path:
    home = tmp_path / "home"
    root = tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    home.mkdir()
    (home / "projects.yaml").write_text(f"projects:\n  p:\n    root: {root.as_posix()}\n", encoding="utf-8")
    for name, text in files.items():
        (q / name).write_text(text, encoding="utf-8")
    return home


def test_deep_flags_what_cannot_run(tmp_path: Path) -> None:
    py = Path(sys.executable).as_posix()
    home = _home(
        tmp_path,
        {
            "ok.yaml": f"task_id: ok\ncommand: {py}\n",
            "nocmd.yaml": "task_id: nocmd\ncommand: definitely-not-a-real-binary-xyz\n",
            "dep.yaml": f"task_id: dep\ncommand: {py}\ndepends_on: [ghost]\n",
            "big.yaml": f"task_id: big\ncommand: {py}\nresources: {{ram_gib: 100000}}\n",
            "paths.yaml": f"task_id: paths\ncommand: {py}\nrequires_paths: [{(tmp_path / 'missing').as_posix()}]\n",
        },
    )
    shallow = validate_home(home)
    deep = validate_home(home, deep=True)
    shallow_msgs = " | ".join(e["error"] for e in shallow["errors"])
    deep_msgs = " | ".join(e["error"] for e in deep["errors"])
    assert "command not found" not in shallow_msgs
    assert "command not found: definitely-not-a-real-binary-xyz" in deep_msgs
    assert "depends on unknown task 'ghost'" in deep_msgs
    assert "exceeds host RAM" in deep_msgs or "psutil" not in sys.modules
    assert any("requires_paths missing" in w["warning"] for w in deep["warnings"])
    assert not any(e["path"].endswith("ok.yaml") for e in deep["errors"])
    assert deep["valid"] is False


def test_multi_document_yaml_is_valid(tmp_path: Path) -> None:
    py = Path(sys.executable).as_posix()
    home = _home(
        tmp_path,
        {"multi.yaml": f"task_id: a\ncommand: {py}\n---\ntask_id: b\ncommand: {py}\n"},
    )
    report = validate_home(home, deep=True)
    assert report["errors"] == []
    assert report["ok"] == 2


@pytest.mark.skipif(os.name != "nt", reason="the warning is about Windows drive-letter paths")
def test_parser_warnings_become_report_warnings_not_stderr(tmp_path: Path, recwarn) -> None:
    py = Path(sys.executable).as_posix()
    inside = (tmp_path / "proj" / "scripts" / "run.py").as_posix()  # absolute AND inside the project root: warned
    home = _home(tmp_path, {"abs.yaml": f"task_id: a\ncommand: {py}\nargs: ['{inside}']\n"})
    report = validate_home(home)
    assert any("absolute" in w["warning"].lower() for w in report["warnings"]), report["warnings"]
    assert not [w for w in recwarn.list if issubclass(w.category, UserWarning)]  # nothing leaked as a Python warning


def test_project_filter_and_json_output(tmp_path: Path, capsys) -> None:
    import json

    from tqdaemon._cli_project import cmd_validate

    py = Path(sys.executable).as_posix()
    home = _home(tmp_path, {"ok.yaml": f"task_id: ok\ncommand: {py}\n"})
    assert validate_home(home, project="ghost")["projects"] == 0
    assert cmd_validate(home, as_json=True, project="p") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["valid"] is True and report["ok"] == 1


def test_project_filter_accepts_a_renamed_projects_old_name(tmp_path: Path) -> None:
    from tqdaemon.db import open_db

    py = Path(sys.executable).as_posix()
    home = _home(tmp_path, {"ok.yaml": f"task_id: ok\ncommand: {py}\n"})
    db = open_db(home / "queue.db")
    db.execute("INSERT INTO project_aliases (old, new, created_at) VALUES ('oldname', 'p', 'x')")
    db.commit()
    db.close()
    assert validate_home(home, project="oldname")["projects"] == 1
    assert validate_home(home, project="p")["projects"] == 1
    assert validate_home(home, project="ghost")["projects"] == 0
