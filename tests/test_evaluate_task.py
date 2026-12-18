"""C-039: evaluate_task is the shared admission decision engine."""

from __future__ import annotations

from tqdaemon.filters import Node, build_filter_context, evaluate_task, filter_task
from tqdaemon.scheduler import occupancy_from_running_rows


def test_evaluate_task_matches_filter_task_alias() -> None:
    node = Node(node_id="local", is_local=True, os="windows", arch="x86_64", ram_gib=64.0, cpu_cores=8.0)
    row = {
        "project": "p",
        "task_id": "t",
        "resources": '{"cpu_cores": 1, "ram_gib": 1}',
        "dispatch": "any",
        "force_run": 0,
        "requires_services": "[]",
        "depends_on": "[]",
        "requires": "{}",
        "requires_approval": 1,
        "approved": 0,
    }
    ctx = build_filter_context(occupancy_from_running_rows([]), {})
    a = evaluate_task(row, node, ctx, cpu=1.0, ram=1.0, gpu=0.0)
    b = filter_task(row, node, ctx, cpu=1.0, ram=1.0, gpu=0.0)
    assert not a.ok and a.reason == b.reason and a.code == b.code
    assert "approval" in (a.reason or "")
