"""``matrix.max_parallel`` caps how many expansions of one matrix run at once."""

from __future__ import annotations

from pathlib import Path

import pytest

from tqdaemon import filters
from tqdaemon.config import Project
from tqdaemon.db import open_db, upsert_task
from tqdaemon.plan import build_plan
from tqdaemon.scheduler import occupancy_from_running_rows
from tqdaemon.taskspec import parse_task_yaml_many

SYSTEM = {"cpu_total_cores": 16, "ram_total_gib": 64.0, "gpu_vram_total_gib": 0.0, "gpus": []}
CFG = {"cpu_limit_pct": 100, "ram_limit_pct": 100}
POOL = "matrix:p/m#2"


def _parse(tmp_path: Path, matrix: str) -> list:
    path = tmp_path / "m.yaml"
    path.write_text(
        f"task_id: m\ncommand: python\nresources: {{cpu_cores: 1, ram_gib: 1}}\nmatrix:\n{matrix}", encoding="utf-8"
    )
    return parse_task_yaml_many(path, Project(name="p", root=tmp_path, queue_dir=tmp_path))


def test_expansions_share_a_pool_sized_by_its_name(tmp_path: Path) -> None:
    tasks = _parse(tmp_path, "  seed: [0, 1, 2, 3]\n  max_parallel: 2\n  reduce: {command: python}\n")
    assert [dict(t.resources.pools) for t in tasks[:-1]] == [{POOL: 1}] * 4
    assert dict(tasks[-1].resources.pools) == {}  # the reduce step is not counted
    assert filters.implicit_pool_size(POOL) == 2
    assert filters.implicit_pool_size("api") is None
    assert filters.pool_size(POOL, {POOL: 5}) == 5  # an explicit size wins


def test_plan_starts_at_most_max_parallel(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    for t in _parse(tmp_path, "  seed: [0, 1, 2, 3]\n  max_parallel: 2\n"):
        upsert_task(db, t)
    db.commit()
    verdicts = [t["verdict"] for t in build_plan(db, cfg=CFG, system=SYSTEM)["tasks"]]
    assert verdicts.count("start") == 2
    db.close()


def test_filter_blocks_when_the_matrix_pool_is_full() -> None:
    res = '{"pools": {"%s": 1}}' % POOL
    occ = occupancy_from_running_rows([{"project": "p", "task_id": f"m_seed{i}", "resources": res} for i in (0, 1)])
    ctx = filters.build_filter_context(occ, {})
    assert filters.filter_pool({"resources": res}, ctx).ok is False


@pytest.mark.parametrize("bad", ["0", "true", "two", "[1]"])
def test_bad_max_parallel_is_rejected(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError, match="max_parallel"):
        _parse(tmp_path, f"  seed: [0, 1]\n  max_parallel: {bad}\n")
