"""F-320: offline `tq add` copies the YAML into the queue folder (so a later sync keeps the tasks)."""

from __future__ import annotations

from pathlib import Path

from tqdaemon._cli_project import cmd_add
from tqdaemon.config import DEFAULT_QUEUE_DIR, load_projects
from tqdaemon.db import open_db
from tqdaemon.yaml_sync import _sync_project, clear_yaml_mtime_cache


def test_offline_add_survives_the_next_sync(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.delenv("TQ_MASTER", raising=False)
    home = tmp_path / "home"
    root = tmp_path / "proj"
    qdir = root / DEFAULT_QUEUE_DIR
    qdir.mkdir(parents=True)
    home.mkdir()
    (home / "projects.yaml").write_text(f"projects:\n  p:\n    root: {root.as_posix()}\n", encoding="utf-8")
    elsewhere = tmp_path / "scratch" / "job.yaml"  # NOT in the queue folder
    elsewhere.parent.mkdir()
    elsewhere.write_text("task_id: job\ncommand: python\n", encoding="utf-8")

    cmd_add(home, str(elsewhere), "p")
    assert "Added: p/job" in capsys.readouterr().out
    assert (qdir / "job.yaml").is_file()  # copied into the queue folder (the bug: it never was)

    clear_yaml_mtime_cache()
    db = open_db(home / "queue.db")
    try:
        stats = _sync_project(db, load_projects(home)["p"], home=home, force=True)
        assert stats["deleted"] == 0
        assert db.execute("SELECT status FROM tasks WHERE project='p' AND task_id='job'").fetchone()[0] == "queued"
    finally:
        db.close()
