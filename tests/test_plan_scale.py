"""Admission dry-run at scale: 1000 queued tasks, invariants and a generous time bound.

Not a benchmark. It catches the regression classes that only show with a big queue: a budget overrun,
a task started ahead of its dependency, non-deterministic order, or a per-task query that makes one
decision pass take many seconds.
"""

from __future__ import annotations

import random
import time

from tests.helpers.master_worker import make_handler_env
from tests.helpers.rows import add_task
from tqdaemon.plan import build_plan

SYSTEM = {"cpu_total_cores": 16, "ram_total_gib": 64.0, "gpu_vram_total_gib": 0.0, "gpus": []}
CFG = {"cpu_limit_pct": 100, "ram_limit_pct": 100}
N = 1000
PROJECTS = 20


def _seed(db) -> dict[str, float]:
    rnd = random.Random(7)
    rams: dict[str, float] = {}
    for i in range(N):
        proj = f"proj{i % PROJECTS}"
        tid = f"t{i}"
        ram = rnd.choice([0.5, 1.0, 2.0, 4.0, 8.0])
        rams[f"{proj}/{tid}"] = ram
        deps = f'["{proj}/t{i - PROJECTS}"]' if i >= PROJECTS and i % 5 == 0 else "[]"
        add_task(
            db,
            proj,
            tid,
            command="x",
            ram=ram,
            args="[]",
            priority=rnd.randint(0, 9),
            depends_on=deps,
            enqueued_at="2026-01-01",
            updated_at="2026-01-01",
        )
    return rams


def test_plan_with_1000_queued_tasks(tmp_path, monkeypatch):
    _, db, _ = make_handler_env(tmp_path)
    monkeypatch.setattr("tqdaemon.resources.ram_used_gib", lambda **_k: 0.0)
    rams = _seed(db)

    t0 = time.perf_counter()
    plan = build_plan(db, CFG, SYSTEM, limit=N)
    elapsed = time.perf_counter() - t0
    again = build_plan(db, CFG, SYSTEM, limit=N)

    assert elapsed < 20.0, f"decision pass over {N} queued tasks took {elapsed:.1f}s"
    assert len(plan["tasks"]) == N
    assert [(e["project"], e["task_id"], e["verdict"]) for e in plan["tasks"]] == [
        (e["project"], e["task_id"], e["verdict"]) for e in again["tasks"]
    ], "same input must give the same order"

    started = [e for e in plan["tasks"] if e["verdict"] == "start"]
    assert started, "an empty host must admit something"
    assert sum(rams[f"{e['project']}/{e['task_id']}"] for e in started) <= SYSTEM["ram_total_gib"] + 1e-6
    assert len(started) <= SYSTEM["cpu_total_cores"]

    by_key = {f"{e['project']}/{e['task_id']}": e for e in plan["tasks"]}
    for key, entry in by_key.items():
        if entry["verdict"] != "start":
            continue
        proj, tid = key.split("/")
        i = int(tid[1:])
        if i >= PROJECTS and i % 5 == 0:
            raise AssertionError(f"{key} started although its dependency is still queued")
