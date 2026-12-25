"""tq why / /api/tasks/<p>/<t>/why / MCP why_not_running."""

from __future__ import annotations

import os
from pathlib import Path

from tests.helpers.master_worker import http_request, make_handler_env, seed_queued_task
from tqdaemon.why import explain_task, format_explanation, format_need_free

SYSTEM = {"cpu_total_cores": 8, "ram_total_gib": 64.0, "gpu_vram_total_gib": 0.0, "gpus": []}


def test_queued_task_with_unmet_dependency_and_block_reason(tmp_path: Path) -> None:
    _h, db, _ = make_handler_env(tmp_path)
    seed_queued_task(db, project="p", task_id="up", dispatch="local")
    seed_queued_task(db, project="p", task_id="down", dispatch="local")
    db.execute("UPDATE tasks SET depends_on='[\"up\"]', block_reason='dependency p/up not done' WHERE task_id='down'")
    db.commit()
    info = explain_task(db, "p", "down", system=SYSTEM)
    assert info["ok"] and info["status"] == "queued"
    assert any("dependency" in r for r in info["reasons"])
    assert info["plan"]["verdict"] == "blocked"
    assert "p/down: queued" in format_explanation(info)


def test_free_task_should_start_and_unknown_task_404(tmp_path: Path, monkeypatch) -> None:
    # Admission reads live host RAM; pin it so the test does not depend on the machine.
    monkeypatch.setattr("tqdaemon.resources.ram_used_gib", lambda **_k: 1.0)
    H, db, _ = make_handler_env(tmp_path)
    seed_queued_task(db, project="p", task_id="free", dispatch="local")
    info = explain_task(db, "p", "free", system=SYSTEM)
    # Wording changed with the approximate dry-run ("nothing blocks it ..."); the verdict is what matters.
    assert info["plan"]["verdict"] == "start" and "nothing blocks it" in info["reasons"][0]
    assert info["plan"]["need"]["cpu_cores"] > 0 and info["plan"]["free"]["cpu_cores"] > 0
    assert "needs CPU" in format_explanation(info) and "free)" in format_explanation(info)
    status, body = http_request(H, "GET", "/api/tasks/p/nope/why")
    assert status == 404 and body["ok"] is False


def test_disabled_and_running(tmp_path: Path) -> None:
    _h, db, _ = make_handler_env(tmp_path)
    seed_queued_task(db, project="p", task_id="off", dispatch="local", enabled=0)
    seed_queued_task(db, project="p", task_id="run", dispatch="local")
    db.execute("UPDATE tasks SET status='running' WHERE task_id='run'")
    db.commit()
    assert any("disabled" in r for r in explain_task(db, "p", "off", system=SYSTEM)["reasons"])
    running = explain_task(db, "p", "run", system=SYSTEM)
    assert running["reasons"] == ["it is running"]
    assert "measured_cpu_cores" not in running  # no resource samples yet


def test_running_why_includes_measured_cpu_from_peak(tmp_path: Path) -> None:
    _h, db, _ = make_handler_env(tmp_path)
    seed_queued_task(db, project="p", task_id="run", dispatch="local")
    db.execute(
        "INSERT INTO runs (project, task_id, status, started_at, peak_cpu_pct) "
        "VALUES ('p', 'run', 'running', '2026-01-01T00:00:00', 25)"
    )
    run_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    db.execute("UPDATE tasks SET status='running', last_run_id=? WHERE task_id='run'", (run_id,))
    db.commit()
    info = explain_task(db, "p", "run", system=SYSTEM)
    assert info["measured_cpu_cores"] == round(0.25 * os.cpu_count(), 2)  # stored as percent of the computer
    assert info["plan"]["need"]["cpu_cores"] > 0


def test_format_need_free_skips_unused_resources() -> None:
    need = {"cpu_cores": 2, "ram_gib": 20, "gpu_vram_gib": 0}
    free = {"cpu_cores": 7, "ram_gib": 10.5, "gpu_vram_gib": 0}
    assert format_need_free(need, free) == "needs CPU 2 cores (7 free) · RAM 20 GiB (10.5 free)"
    assert format_need_free({"cpu_cores": 0}, {}) == "needs no declared resources"
