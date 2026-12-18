"""tq run — ad-hoc YAML from argv."""

from __future__ import annotations

from pathlib import Path

import yaml

from tqdaemon._cli_run import _parse_gib, build_run_yaml, cmd_run, cmd_wrap, project_from_cwd
from tqdaemon.config import DEFAULT_QUEUE_DIR, Project
from tqdaemon.db import open_db
from tqdaemon.submit import submit_yaml_to_queue


def test_build_run_yaml_resources() -> None:
    tid, text = build_run_yaml(
        ["python", "train.py", "--epochs", "50"],
        ram_gib=8,
        vram_gib=4,
        cpu_cores=2,
        task_id="run-train-test",
    )
    assert tid == "run-train-test"
    doc = yaml.safe_load(text)
    assert doc["command"] == "python"
    assert doc["args"] == ["train.py", "--epochs", "50"]
    assert doc["enabled"] is True
    assert doc["resources"]["ram_gib"] == 8
    assert doc["resources"]["gpu_vram_gib"] == 4
    assert doc["resources"]["cpu_cores"] == 2


def test_build_run_yaml_defaults() -> None:
    _, text = build_run_yaml(["echo", "hi"], task_id="run-echo")
    doc = yaml.safe_load(text)
    assert doc["resources"]["cpu_cores"] == 1
    assert doc["resources"]["ram_gib"] == 0.5


def test_project_from_cwd(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "proj"
    (root / "experiments" / "operator_queue").mkdir(parents=True)
    (home / "projects.yaml").write_text(
        f"projects:\n  demo:\n    root: {root.as_posix()}\n",
        encoding="utf-8",
    )
    assert project_from_cwd(home, cwd=root / "experiments") == "demo"
    assert project_from_cwd(home, cwd=tmp_path) is None


def test_cmd_run_via_master(tmp_path: Path, capsys, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "projects.yaml").write_text("projects: {}\n", encoding="utf-8")

    def fake_via(home_arg, method, path, body=None, timeout=None):  # noqa: ANN001
        assert method == "POST" and path == "/api/cli/add"
        assert body["project"] == "p"
        doc = yaml.safe_load(body["yaml_text"])
        assert doc["resources"]["ram_gib"] == 2.0
        assert doc["command"] == "python"
        return {"ok": True, "task_ids": [doc["task_id"]]}

    monkeypatch.setattr("tqdaemon.master_client.via_master", fake_via)
    rc = cmd_run(home, ["--project", "p", "--ram", "2", "--", "python", "-c", "print(1)"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Queued: p/run-" in out


def test_cmd_run_no_project(tmp_path: Path, capsys) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "projects.yaml").write_text("projects: {}\n", encoding="utf-8")
    rc = cmd_run(home, ["--", "python", "-c", "1"])
    assert rc == 1
    assert "no --project" in capsys.readouterr().err


def test_parse_gib() -> None:
    assert _parse_gib("4") == 4.0
    assert _parse_gib("4gb") == 4.0
    assert _parse_gib("4GiB") == 4.0
    assert _parse_gib("1.5g") == 1.5


def test_cmd_wrap_gpu_alias(tmp_path: Path, capsys, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "projects.yaml").write_text("projects: {}\n", encoding="utf-8")

    def fake_via(home_arg, method, path, body=None, timeout=None):  # noqa: ANN001
        doc = yaml.safe_load(body["yaml_text"])
        assert doc["resources"]["gpu_vram_gib"] == 4.0
        assert doc["description"].startswith("tq wrap:")
        return {"ok": True, "task_ids": [doc["task_id"]]}

    monkeypatch.setattr("tqdaemon.master_client.via_master", fake_via)
    rc = cmd_wrap(home, ["--project", "p", "--gpu", "4gb", "--", "pytest", "-q"])
    assert rc == 0
    assert "Queued: p/run-" in capsys.readouterr().out


def test_submit_built_yaml(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    db = open_db(home / "queue.db")
    proj = Project(name="p", root=root, queue_dir=q)
    tid, text = build_run_yaml(["python", "x.py"], ram_gib=1, task_id="run-x")
    out = submit_yaml_to_queue(db, proj, text, filename=f"{tid}.yaml", via="test")
    assert out["ok"]
    assert "run-x" in out["task_ids"]
    db.close()
