"""C-047: worker accept diagnosis (offline / project allow-list / capacity)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from tests.helpers.master_worker import http_request, make_handler_env, seed_queued_task
from tqdaemon.db import open_db
from tqdaemon.worker_accept import diagnose_worker_accept


def _insert_worker(db, worker_id: str, *, projects: list[str], status: str = "online", vram: float = 0.0):
    now = datetime.now(UTC).isoformat()
    db.execute(
        "INSERT INTO workers (worker_id, os, arch, status, last_seen, cpu_cores, ram_gib, gpu_vram_gib, "
        "projects, gpus_json) VALUES (?, 'linux', 'x86_64', ?, ?, 8, 32, ?, ?, ?)",
        (
            worker_id,
            status,
            now,
            vram,
            json.dumps(projects),
            json.dumps([{"index": 0, "vram_gib": vram, "vram_used_gib": 0.0}]) if vram else "[]",
        ),
    )
    db.commit()


def test_missing_worker_and_project_gate(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    db = open_db(home / "q.db")
    seed_queued_task(db, project="demo", task_id="t1", resources={"cpu_cores": 1, "ram_gib": 1})
    miss = diagnose_worker_accept(db, "w-missing", "demo", "t1")
    assert miss["ok"] is False
    assert any(b["gate"] == "lookup" for b in miss["blockers"])

    _insert_worker(db, "w1", projects=["other"])
    blocked = diagnose_worker_accept(db, "w1", "demo", "t1")
    assert blocked["can_accept"] is False
    assert any(b["gate"] == "project_allowed" for b in blocked["blockers"])


def test_online_worker_with_project_can_accept(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    db = open_db(home / "q.db")
    seed_queued_task(db, project="demo", task_id="t1", resources={"cpu_cores": 1, "ram_gib": 1})
    _insert_worker(db, "w1", projects=["demo"])
    ok = diagnose_worker_accept(db, "w1", "demo", "t1")
    assert ok["ok"] is True
    assert ok["can_accept"] is True
    assert ok["blockers"] == []


def test_http_worker_accept_route(tmp_path: Path) -> None:
    home = tmp_path / "home"
    proj = tmp_path / "proj"
    proj.mkdir(parents=True)
    H, db, _ = make_handler_env(home, projects={"demo": proj})
    seed_queued_task(db, project="demo", task_id="t1", resources={"cpu_cores": 1, "ram_gib": 1})
    _insert_worker(db, "w1", projects=["other"])
    code, body = http_request(H, "GET", "/api/worker-accept?worker_id=w1&project=demo&task_id=t1")
    assert code == 200
    assert body["can_accept"] is False
    assert any(b["gate"] == "project_allowed" for b in body["blockers"])
