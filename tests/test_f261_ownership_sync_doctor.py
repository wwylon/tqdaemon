"""F-261: force transfers ownership; claim; patch --force; retry keeps enabled; sync reconciles."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from tqdaemon._cli_task import cmd_claim, cmd_patch
from tqdaemon._db_tasks import get_task, retry_task, transfer_ownership_after_force
from tqdaemon.cli import main
from tqdaemon.db import open_db
from tqdaemon.ownership import enforce_ownership
from tqdaemon.yaml_sync import clear_yaml_mtime_cache


def _seed(
    home: Path,
    *,
    started_by: str | None = "alice",
    status: str = "completed",
    enabled: int = 1,
    yaml_source: str | None = None,
) -> None:
    db = open_db(home / "queue.db")
    now = datetime.now(UTC).isoformat()
    src = yaml_source or str(home / "t1.yaml")
    db.execute(
        "INSERT INTO tasks (project, task_id, status, command, enqueued_at, updated_at, enabled, "
        "started_by, yaml_source) VALUES ('p', 't1', ?, 'true', ?, ?, ?, ?, ?)",
        (status, now, now, enabled, started_by, src),
    )
    db.commit()
    db.close()


def test_transfer_ownership_claims_or_clears(tmp_path: Path) -> None:
    _seed(tmp_path, started_by="alice")
    db = open_db(tmp_path / "queue.db")
    assert transfer_ownership_after_force(db, "p", "t1", "bob") == "claimed:bob"
    assert get_task(db, "p", "t1")["started_by"] == "bob"
    assert transfer_ownership_after_force(db, "p", "t1", None) == "cleared"
    assert not get_task(db, "p", "t1")["started_by"]
    db.close()


def test_enforce_ownership_force_claims(tmp_path: Path) -> None:
    _seed(tmp_path, started_by="alice")
    db = open_db(tmp_path / "queue.db")
    assert enforce_ownership(db, "p", "t1", operator="bob", force=True) is None
    assert get_task(db, "p", "t1")["started_by"] == "bob"
    db.close()


def test_cmd_claim_requires_operator(tmp_path: Path, monkeypatch, capsys) -> None:
    _seed(tmp_path, started_by="alice")
    monkeypatch.delenv("TQ_OPERATOR", raising=False)
    assert cmd_claim(tmp_path, "p/t1") == 1
    monkeypatch.setenv("TQ_OPERATOR", "carol")
    assert cmd_claim(tmp_path, "p/t1") == 0
    out = capsys.readouterr().out
    assert "carol" in out
    row = get_task(open_db(tmp_path / "queue.db"), "p", "t1")
    assert row["started_by"] == "carol"


def test_retry_does_not_flip_enabled(tmp_path: Path) -> None:
    _seed(tmp_path, started_by=None, status="failed", enabled=1)
    db = open_db(tmp_path / "queue.db")
    assert retry_task(db, "p", "t1") is True
    row = get_task(db, "p", "t1")
    assert row["status"] == "queued"
    assert int(row["enabled"]) == 1
    # Disabled terminal: normal retry refuses; force_enable re-enables (group restart).
    db.execute("UPDATE tasks SET status='completed', enabled=0 WHERE project='p' AND task_id='t1'")
    db.commit()
    assert retry_task(db, "p", "t1") is False
    assert int(get_task(db, "p", "t1")["enabled"]) == 0
    assert retry_task(db, "p", "t1", force_enable=True) is True
    assert int(get_task(db, "p", "t1")["enabled"]) == 1
    db.close()


def test_patch_force_flag_parsed(tmp_path: Path, monkeypatch) -> None:
    """CLI accepts --force anywhere among patch args (offline path)."""
    qdir = tmp_path / "experiments" / "operator_queue"
    qdir.mkdir(parents=True)
    yml = qdir / "t1.yaml"
    yml.write_text("task_id: t1\nenabled: true\ncommand: echo\n", encoding="utf-8")
    _seed(tmp_path, started_by="alice", yaml_source=str(yml))
    # Register project so offline patch can upsert.
    (tmp_path / "projects.yaml").write_text(
        f"projects:\n  p:\n    root: {tmp_path.as_posix()}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TQ_OPERATOR", "bob")
    monkeypatch.setenv("TQDAEMON_HOME", str(tmp_path))
    # No daemon → offline patch with --force.
    assert cmd_patch(tmp_path, "p/t1", ["enabled=false"], force=True) == 0
    row = get_task(open_db(tmp_path / "queue.db"), "p", "t1")
    assert int(row["enabled"]) == 0
    assert row["started_by"] == "bob"  # force transferred ownership


def test_sync_reconciles_enabled_on_cache_hit(tmp_path: Path) -> None:
    from tqdaemon.config import Project
    from tqdaemon.yaml_sync import _sync_project

    qdir = tmp_path / "queue"
    qdir.mkdir()
    (qdir / "a.yaml").write_text("task_id: a1\nenabled: false\ncommand: echo\n", encoding="utf-8")
    proj = Project(name="p", root=tmp_path, queue_dir=qdir)
    db = open_db(tmp_path / "q.db")
    clear_yaml_mtime_cache()
    assert _sync_project(db, proj)["upserted"] >= 1
    row = db.execute("SELECT enabled FROM tasks WHERE task_id='a1'").fetchone()
    assert int(row["enabled"]) == 0
    # Drift DB enabled without touching YAML mtime.
    db.execute("UPDATE tasks SET enabled = 1 WHERE task_id='a1'")
    db.commit()
    r2 = _sync_project(db, proj)
    assert r2["upserted"] >= 1
    row = db.execute("SELECT enabled FROM tasks WHERE task_id='a1'").fetchone()
    assert int(row["enabled"]) == 0
    db.close()


def test_version_flag(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("TQDAEMON_HOME", str(tmp_path))
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == __import__("tqdaemon").__version__
    assert main(["-V"]) == 0
    assert capsys.readouterr().out.strip() == __import__("tqdaemon").__version__
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == __import__("tqdaemon").__version__


def test_doctor_dirty_boot_lines(tmp_path: Path, capsys) -> None:
    from tqdaemon._cli_admin import cmd_doctor
    from tqdaemon.db import (
        DAEMON_EVENT_DIRTY_RESTART,
        DAEMON_EVENT_ORPHAN_REQUEUE,
        DAEMON_EVENT_START,
        insert_daemon_event,
        set_config,
    )

    db = open_db(tmp_path / "queue.db")
    # Order matters for last_boot_kind: dirty_restart must sit immediately under start.
    insert_daemon_event(
        db,
        DAEMON_EVENT_DIRTY_RESTART,
        pid=1,
        detail={"prev_pid": 99, "had_clean": False, "last_kind": "start"},
    )
    insert_daemon_event(db, DAEMON_EVENT_START, pid=1)
    insert_daemon_event(
        db,
        DAEMON_EVENT_ORPHAN_REQUEUE,
        pid=1,
        detail={"orphans": 1, "tasks": ["med/x"]},
    )
    set_config(db, "bind_host", "0.0.0.0")
    db.close()
    (tmp_path / "daemon.log").write_text("line\n", encoding="utf-8")
    cmd_doctor(tmp_path)
    out = capsys.readouterr().out
    assert "last_boot:         dirty" in out
    assert "dirty_boot_cause:" in out
    assert "dirty_boot_orphans:" in out and "med/x" in out
    assert "WARNING: bind_host is not loopback" in out
