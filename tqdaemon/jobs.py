"""Tiny in-process background-job registry (audit 2026-11b C7 / feature 4).

Long admin operations (bulk archive) must not hold one HTTP request open past the client timeout.
``submit`` runs ``fn`` on a daemon thread and returns a job id; ``GET /api/jobs/<id>`` polls it.
State is in memory only: a daemon restart forgets jobs (the operation itself is idempotent/batched).
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

MAX_JOBS = 50
_lock = threading.Lock()
_jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()


class JobRegistryFull(RuntimeError):
    """Raised when ``MAX_JOBS`` slots are occupied by still-running jobs (F-263)."""


def submit(kind: str, fn: Callable[[], dict[str, Any]]) -> str:
    """Run ``fn`` in the background; its returned dict becomes the job ``result``.

    F-263: only terminal (``done``/``error``) jobs are evicted. If every slot is
    still ``running``, raise :class:`JobRegistryFull` instead of dropping live work.
    """
    job_id = uuid.uuid4().hex[:12]
    job: dict[str, Any] = {
        "id": job_id,
        "kind": kind,
        "state": "running",
        "started": time.time(),
        "progress": None,
    }
    with _lock:
        while len(_jobs) >= MAX_JOBS:
            victim = next(
                (jid for jid, j in _jobs.items() if j.get("state") in ("done", "error")),
                None,
            )
            if victim is None:
                raise JobRegistryFull(f"too many running jobs (max {MAX_JOBS})")
            del _jobs[victim]
        _jobs[job_id] = job

    def _run() -> None:
        try:
            result = fn()
            update = {"state": "done", "result": result, "progress": None}
        except Exception as exc:  # noqa: BLE001 - a job failure is reported to the poller, never raised
            update = {"state": "error", "error": f"{type(exc).__name__}: {exc}"}
        with _lock:
            job.update(update)
            job["finished"] = time.time()

    threading.Thread(target=_run, name=f"tq-job-{kind}", daemon=True).start()
    return job_id


def set_progress(job_id: str, progress: dict[str, Any] | None) -> None:
    """Optional live progress for pollers (e.g. ``{done, total, message}``)."""
    with _lock:
        job = _jobs.get(job_id)
        if job is not None and job.get("state") == "running":
            job["progress"] = progress


def get(job_id: str) -> dict[str, Any] | None:
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job is not None else None


def list_jobs(*, running_only: bool = False) -> list[dict[str, Any]]:
    """Snapshot of in-memory jobs (newest first) for the UI jobs panel."""
    with _lock:
        items = [dict(j) for j in reversed(_jobs.values())]
    if running_only:
        items = [j for j in items if j.get("state") == "running"]
    return items
