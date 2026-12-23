"""R4 (code health 2026-12-21): running_dependents matches the per-key scan and reads running tasks once."""

from __future__ import annotations

import json
import random

import pytest

from tests.helpers.rows import add_task
from tqdaemon._db_tasks import running_dependents
from tqdaemon.db import collect_running_dependents, open_db

_STATUSES = ["queued", "running", "completed", "failed", "stopped"]


def _random_graph(conn, seed: int) -> list[tuple[str, str]]:
    rng = random.Random(seed)
    keys = [(rng.choice(["p", "q"]), f"t{i}") for i in range(40)]
    keys = list(dict.fromkeys(keys))
    for project, task_id in keys:
        refs = []
        for _ in range(rng.randint(0, 3)):
            dp, di = rng.choice(keys)
            refs.append(di if dp == project else f"{dp}/{di}")
        if rng.random() < 0.2:
            refs.append("missing_task")
        or_refs = refs[: rng.randint(0, len(refs))]
        and_refs = [r for r in refs if r not in or_refs]
        add_task(
            conn,
            project,
            task_id,
            status=rng.choice(_STATUSES),
            depends_on=json.dumps(and_refs),
            depends_on_any=json.dumps(or_refs),
        )
    conn.commit()
    return keys


@pytest.mark.parametrize("seed", range(25))
def test_bulk_matches_per_key_scan(tmp_path, seed) -> None:
    conn = open_db(tmp_path / f"q{seed}.db")
    keys = _random_graph(conn, seed)
    chosen = random.Random(seed + 1000).sample(keys, 10)
    expected = [(k, d) for k in chosen for d in collect_running_dependents(conn, *k)]
    assert running_dependents(conn, chosen) == expected


def test_one_read_of_running_tasks_for_a_large_batch(tmp_path) -> None:
    conn = open_db(tmp_path / "q.db")
    for i in range(50):
        add_task(conn, "p", f"r{i}", status="running", depends_on_any=json.dumps([f"u{i % 5}", f"u{(i + 1) % 5}"]))
    for i in range(200):
        add_task(conn, "p", f"u{i}", status="completed")
    conn.commit()
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    running_dependents(conn, [("p", f"u{i}") for i in range(200)])
    conn.set_trace_callback(None)
    running_scans = [s for s in statements if "status = 'running'" in s]
    assert len(running_scans) == 1
    assert len(statements) <= 3
