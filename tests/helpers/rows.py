"""Row factories for tests: tasks, runs and running tasks with their run linked (``tasks.last_run_id``).

Hand-written ``INSERT INTO tasks`` / ``runs`` statements in ~90 test files had to know every column that admission and
capacity read; when F-274 started joining ``runs`` on ``tasks.last_run_id`` every such test that forgot the link broke.
Use these instead of raw SQL for new tests.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime


def _now() -> str:
    return datetime.now(UTC).isoformat()


def add_task(
    db: sqlite3.Connection,
    project: str = "p",
    task_id: str = "t",
    *,
    status: str = "queued",
    enabled: int = 1,
    command: str = "true",
    cpu: int = 1,
    ram: float = 0.0,
    vram: float = 0.0,
    **columns: object,
) -> None:
    """Insert one task row; any extra keyword is written to the column of that name."""
    now = _now()
    values: dict[str, object] = {
        "project": project,
        "task_id": task_id,
        "status": status,
        "enabled": enabled,
        "command": command,
        "resources": json.dumps({"cpu_cores": cpu, "ram_gib": ram, "gpu_vram_gib": vram}),
        "enqueued_at": now,
        "updated_at": now,
        **columns,
    }
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    db.execute(f"INSERT INTO tasks ({names}) VALUES ({marks})", tuple(values.values()))  # noqa: S608 - test helper
    db.commit()


def add_run(
    db: sqlite3.Connection,
    project: str = "p",
    task_id: str = "t",
    *,
    status: str = "completed",
    worker_id: str | None = None,
    log_path: str = "x.log",
    link: bool = True,
    started_at: str | None = None,
) -> int:
    """Insert a run for an existing task and (``link``) point ``tasks.last_run_id`` at it. Returns the run id."""
    now = started_at or _now()
    finished = None if status == "running" else now
    cur = db.execute(
        "INSERT INTO runs (project, task_id, started_at, finished_at, status, log_path, worker_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (project, task_id, now, finished, status, log_path, worker_id),
    )
    run_id = int(cur.lastrowid or 0)
    if link:
        db.execute("UPDATE tasks SET last_run_id = ? WHERE project = ? AND task_id = ?", (run_id, project, task_id))
    db.commit()
    return run_id


def add_running_task(
    db: sqlite3.Connection,
    project: str = "p",
    task_id: str = "t",
    *,
    worker_id: str | None = None,
    cpu: int = 1,
    ram: float = 0.0,
    vram: float = 0.0,
    **columns: object,
) -> int:
    """A task that is running, with its run row linked (what capacity / admission look at). Returns the run id."""
    add_task(db, project, task_id, status="running", cpu=cpu, ram=ram, vram=vram, **columns)
    return add_run(db, project, task_id, status="running", worker_id=worker_id)
