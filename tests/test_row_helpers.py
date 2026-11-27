"""tests/helpers/rows.py: the factories produce rows the capacity/admission queries understand."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.rows import add_run, add_running_task, add_task
from tqdaemon.capacity import build_capacity
from tqdaemon.db import get_task, open_db


def test_add_task_defaults_and_extra_columns(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    add_task(db, "p", "a", priority=77, ram=2.5)
    row = get_task(db, "p", "a")
    assert row["status"] == "queued" and row["priority"] == 77 and '"ram_gib": 2.5' in row["resources"]
    db.close()


def test_add_run_links_the_task_to_its_run(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    add_task(db, "p", "a", status="completed")
    rid = add_run(db, "p", "a")
    assert db.execute("SELECT last_run_id FROM tasks WHERE task_id='a'").fetchone()[0] == rid
    other = add_run(db, "p", "a", link=False)
    assert db.execute("SELECT last_run_id FROM tasks WHERE task_id='a'").fetchone()[0] == rid != other
    db.close()


def test_running_task_is_visible_to_capacity(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    add_running_task(db, "p", "busy", cpu=3)
    free = build_capacity(db, {"cpu_limit_pct": 100, "gpu_limit_pct": 100, "ram_limit_pct": 100})["master"]
    total = free["cpu_cores_total"]
    assert free["cpu_cores_free"] == round(total - 3, 2)
    db.close()
