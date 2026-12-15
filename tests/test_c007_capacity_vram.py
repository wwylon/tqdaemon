"""C-007 / C-010: capacity local free uses max(live, declared), not live+declared."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.master_worker import seed_queued_task
from tqdaemon.capacity import build_capacity
from tqdaemon.db import open_db


def _seed_running(db, *, gpu_vram_gib: float) -> None:
    seed_queued_task(db, project="p", task_id="t", dispatch="local")
    db.execute(
        "UPDATE tasks SET status='running', resources=? WHERE project='p' AND task_id='t'",
        (f'{{"cpu_cores":1,"gpu_vram_gib":{gpu_vram_gib},"ram_gib":1.0}}',),
    )
    db.execute("INSERT INTO runs (project, task_id, status, started_at) VALUES ('p','t','running',datetime('now'))")
    run_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    db.execute("UPDATE tasks SET last_run_id=? WHERE project='p' AND task_id='t'", (run_id,))
    db.commit()


def test_capacity_local_vram_max_live_declared(tmp_path: Path, monkeypatch) -> None:
    """8 GiB card, 3 GiB live used, task declares 5 GiB → free = 8 − max(3,5) = 3."""

    def _detect():
        return {
            "cpu_total_cores": 8,
            "ram_total_gib": 32.0,
            "ram_used_gib": 4.0,
            "gpu_name": "Fake",
            "gpu_vram_total_gib": 8.0,
            "gpus": [{"index": 0, "name": "Fake", "vram_gib": 8.0, "vram_used_gib": 3.0}],
        }

    monkeypatch.setattr("tqdaemon.capacity.detect_system", _detect)
    monkeypatch.setattr("tqdaemon.capacity.ram_used_gib", lambda **_k: 4.0)
    db = open_db(tmp_path / "q.db")
    _seed_running(db, gpu_vram_gib=5.0)
    cap = build_capacity(db, {"cpu_limit_pct": 100, "gpu_limit_pct": 100, "ram_limit_pct": 100})
    gpus = cap["master"]["gpus"]
    assert len(gpus) == 1
    assert gpus[0]["vram_gib_free"] == 3.0
    assert gpus[0]["vram_gib_reserved"] == 5.0


def test_capacity_does_not_double_count_when_live_covers_declared(tmp_path: Path, monkeypatch) -> None:
    """Live already 6 GiB, declare 5 → free = 8 − max(6,5) = 2 (not 8−6−5)."""

    def _detect():
        return {
            "cpu_total_cores": 8,
            "ram_total_gib": 32.0,
            "ram_used_gib": 4.0,
            "gpu_name": "Fake",
            "gpu_vram_total_gib": 8.0,
            "gpus": [{"index": 0, "name": "Fake", "vram_gib": 8.0, "vram_used_gib": 6.0}],
        }

    monkeypatch.setattr("tqdaemon.capacity.detect_system", _detect)
    monkeypatch.setattr("tqdaemon.capacity.ram_used_gib", lambda **_k: 4.0)
    db = open_db(tmp_path / "q.db")
    _seed_running(db, gpu_vram_gib=5.0)
    cap = build_capacity(db, {"cpu_limit_pct": 100, "gpu_limit_pct": 100, "ram_limit_pct": 100})
    assert cap["master"]["gpus"][0]["vram_gib_free"] == 2.0
