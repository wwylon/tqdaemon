"""Wave A correctness: F-262 pause/sync, F-263 jobs, F-265 leases, F-266 antiflap."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tqdaemon import jobs
from tqdaemon.db import open_db
from tqdaemon.operator_features import pause_task
from tqdaemon.yaml_sync import clear_yaml_mtime_cache


def _budget(*, used: float, total: float = 64.0, soft: int = 80, hard: int = 95):
    from tqdaemon.resources import ResourceBudget

    system = {
        "cpu_total_cores": 8,
        "ram_total_gib": total,
        "gpu_vram_total_gib": 0.0,
        "gpus": [],
    }
    cfg = {"cpu_limit_pct": 100, "gpu_limit_pct": 100, "ram_limit_pct": soft, "ram_hard_limit_pct": hard}
    b = ResourceBudget(system, cfg)
    b.ram_live = used
    b.ram_reserved = used
    return b


def test_f262_cache_hit_does_not_reenable_paused_task(tmp_path: Path) -> None:
    from tqdaemon.config import Project
    from tqdaemon.yaml_sync import _sync_project

    qdir = tmp_path / "queue"
    qdir.mkdir()
    yml = qdir / "a.yaml"
    yml.write_text("task_id: a1\nenabled: true\ncommand: echo\n", encoding="utf-8")
    proj = Project(name="p", root=tmp_path, queue_dir=qdir)
    db = open_db(tmp_path / "q.db")
    clear_yaml_mtime_cache()
    assert _sync_project(db, proj)["upserted"] >= 1
    # Operator pause left status=disabled; YAML still enabled:true (mtime unchanged → cache hit).
    db.execute("UPDATE tasks SET enabled = 0, status = 'disabled' WHERE project = 'p' AND task_id = 'a1'")
    db.commit()
    r2 = _sync_project(db, proj)
    assert r2["upserted"] == 0  # cache hit must not flip enabled back to 1
    row = db.execute("SELECT enabled, status FROM tasks WHERE task_id='a1'").fetchone()
    assert int(row["enabled"]) == 0
    assert row["status"] == "disabled"
    db.close()


def test_f262_pause_requires_yaml_patch(tmp_path: Path) -> None:
    qdir = tmp_path / "queue"
    qdir.mkdir()
    yml = qdir / "a.yaml"
    yml.write_text("task_id: a1\nenabled: true\ncommand: echo\n", encoding="utf-8")
    db = open_db(tmp_path / "q.db")
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO tasks (project, task_id, status, command, enqueued_at, updated_at, enabled, yaml_source) "
        "VALUES ('p','a1','queued','echo',?,?,1,?)",
        (now, now, str(yml)),
    )
    db.commit()
    ok, err = pause_task(db, "p", "a1")
    assert ok, err
    assert "enabled: false" in yml.read_text(encoding="utf-8").lower()
    row = db.execute("SELECT enabled, status FROM tasks WHERE task_id='a1'").fetchone()
    assert int(row["enabled"]) == 0 and row["status"] == "disabled"
    db.close()


def test_f263_running_jobs_not_evicted() -> None:
    gate = {"go": False}

    def slow() -> dict:
        while not gate["go"]:
            time.sleep(0.01)
        return {"ok": True}

    running_ids = [jobs.submit("t", slow) for _ in range(jobs.MAX_JOBS)]
    with pytest.raises(jobs.JobRegistryFull):
        jobs.submit("t", lambda: {})
    for jid in running_ids:
        j = jobs.get(jid)
        assert j is not None and j["state"] == "running"
    gate["go"] = True
    for jid in running_ids:
        for _ in range(400):
            j = jobs.get(jid)
            if j and j["state"] != "running":
                break
            time.sleep(0.01)


def test_f265_waiting_lease_not_expired_on_dead_pid(tmp_path: Path, monkeypatch) -> None:
    from tqdaemon import leases

    conn = open_db(tmp_path / "q.db")
    waiting = leases.create_lease(conn, vram_gib=1.0, pid=999999)
    monkeypatch.setattr(leases, "_pid_alive", lambda pid: False)
    assert leases.expire_stale(conn, now=datetime.now(UTC)) == 0
    assert leases.get_lease(conn, waiting)["status"] == "waiting"
    later = datetime.now(UTC) + timedelta(seconds=leases.MAX_TTL_SEC + 1)
    assert leases.expire_stale(conn, now=later) == 1
    assert leases.get_lease(conn, waiting)["status"] == "expired"
    conn.close()


def test_f266_antiflap_uses_own_peak_not_sibling_hint() -> None:
    b = _budget(used=50.0, soft=80, hard=95)  # hard ≈ 60.8
    # Sibling estimate 28 must not block when own capped peak is 4.
    blocked, _ = b.antiflap_ram(28.0, 4.0)
    assert not blocked
    assert not b.antiflap_ram(4.0)[0]
    blocked3, reason = b.antiflap_ram(20.0)
    assert blocked3
    assert "hard" in reason.lower()
