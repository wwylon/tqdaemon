"""``progress_timeout_sec``: has an opted-in local run printed nothing for too long?"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from tqdaemon import config as tqconfig


def _held(home: Path, project: str, task_id: str) -> bool:
    try:
        data = json.loads(tqconfig.control_path(home, project, task_id).read_text(encoding="utf-8"))
        return data.get("action") in ("hold", "suspend")
    except (OSError, ValueError, AttributeError):
        return False


def stalled(run: Any, timeout_sec: int, home: Path, *, now: float | None = None) -> bool:
    """True when *run* has been silent for ``timeout_sec`` while this daemon was watching it.

    The clock never starts before the first check, so a run adopted after a restart is not judged on silence the
    new daemon did not see. A held or suspending task is silent on purpose and restarts the clock.
    """
    if timeout_sec <= 0:
        return False
    now = time.monotonic() if now is None else now
    since = getattr(run, "_stall_since", None)
    if since is None or _held(home, run.project, run.task_id):
        run._stall_since = now
        return False
    return min(run.idle_sec(), now - since) >= timeout_sec
