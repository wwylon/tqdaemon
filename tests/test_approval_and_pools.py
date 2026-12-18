"""requires_approval holds each start; resource pools count users."""

from __future__ import annotations

from pathlib import Path

import pytest

from tqdaemon import filters
from tqdaemon.config import Project
from tqdaemon.db import get_task, open_db, upsert_task
from tqdaemon.mutations import approve_task_row
from tqdaemon.plan import build_plan
from tqdaemon.scheduler import occupancy_from_running_rows
from tqdaemon.taskspec import parse_task_yaml

SYSTEM = {"cpu_total_cores": 8, "ram_total_gib": 64.0, "gpu_vram_total_gib": 0.0, "gpus": []}
CFG = {"cpu_limit_pct": 100, "ram_limit_pct": 100, "pools": "api=1"}


def _add(db, root: Path, tid: str, extra: str) -> None:
    path = root / f"{tid}.yaml"
    path.write_text(f"task_id: {tid}\ncommand: python\n{extra}", encoding="utf-8")
    upsert_task(db, parse_task_yaml(path, Project(name="p", root=root, queue_dir=root)))
    db.commit()


def _verdicts(db) -> dict[str, str]:
    return {t["task_id"]: t["reason"] or t["verdict"] for t in build_plan(db, cfg=CFG, system=SYSTEM)["tasks"]}


def test_approval_covers_one_start_of_the_same_command(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    _add(db, tmp_path, "t", "requires_approval: true\n")
    assert "waiting for approval" in _verdicts(db)["t"]
    assert approve_task_row(db, "p", "t")["ok"]
    assert _verdicts(db) == {"t": "start"}
    _add(db, tmp_path, "t", "requires_approval: true\n")  # unchanged re-sync keeps it
    assert get_task(db, "p", "t")["approved"] == 1
    _add(db, tmp_path, "t", "requires_approval: true\nargs: [other]\n")
    assert get_task(db, "p", "t")["approved"] == 0
    approve_task_row(db, "p", "t")
    db.execute("INSERT INTO runs (project, task_id, status, started_at) VALUES ('p', 't', 'running', '2026-01-01')")
    assert get_task(db, "p", "t")["approved"] == 0
    assert not approve_task_row(db, "p", "missing")["ok"]
    db.close()


def test_pool_admits_up_to_its_size(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    for tid in ("a", "b"):
        _add(db, tmp_path, tid, "resources: {cpu_cores: 1, ram_gib: 1, pools: {api: 1}}\n")
    _add(db, tmp_path, "c", "resources: {cpu_cores: 1, ram_gib: 1, pools: {unsized: 1}}\n")
    got = _verdicts(db)
    assert "start" in (got["a"], got["b"])
    assert any(got[x].startswith("pool api:") for x in ("a", "b"))
    assert "unsized" in got["c"] and got["c"].startswith("pool ")
    db.close()


@pytest.mark.parametrize("pools", ["[api]", "{api: 0}", "{api: x}"])
def test_bad_pool_declaration_is_rejected(tmp_path: Path, pools: str) -> None:
    db = open_db(tmp_path / "q.db")
    with pytest.raises(ValueError, match="pools"):
        _add(db, tmp_path, "t", f"resources: {{pools: {pools}}}\n")
    db.close()


def test_scheduler_filters(tmp_path: Path) -> None:
    row = {"requires_approval": 1, "approved": 0}
    assert filters.filter_approval(row).ok is False
    running = [{"project": "p", "task_id": "a", "resources": '{"pools": {"api": 1}}'}]
    occ = occupancy_from_running_rows(running)
    ctx = filters.build_filter_context(occ, {"pools": "api=1"})
    assert filters.filter_pool({"resources": '{"pools": {"api": 1}}'}, ctx).ok is False
    assert filters.filter_pool({"resources": "{}"}, ctx).ok
