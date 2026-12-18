"""The dry-run plan applies resource locks the way the scheduler does."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.rows import add_task
from tqdaemon.db import open_db
from tqdaemon.plan import build_plan

SYSTEM = {"cpu_total_cores": 8, "ram_total_gib": 64.0, "gpu_vram_total_gib": 0.0, "gpus": []}


def test_only_one_holder_of_a_lock_would_start(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    for tid in ("a", "b"):
        add_task(db, task_id=tid, status="queued")
    db.execute("""UPDATE tasks SET resources = '{"cpu_cores": 1, "ram_gib": 1, "locks": ["db"]}'""")
    db.commit()
    verdicts = {
        t["task_id"]: (t["verdict"], t["reason"])
        for t in build_plan(db, cfg={"cpu_limit_pct": 100, "ram_limit_pct": 100}, system=SYSTEM)["tasks"]
    }
    assert sorted(v for v, _ in verdicts.values()) == ["blocked", "start"]
    assert any("lock(s) held" in reason and "db" in reason for _, reason in verdicts.values())
    db.close()
