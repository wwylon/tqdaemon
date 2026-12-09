"""Say who may be holding the database when a write times out ("database is locked").

The holder has not been identified from logs alone, so on a lock error the daemon records every thread's stack and the
other tq processes. At most once per ``MIN_GAP_SEC``; runs on its own thread because listing processes can be slow.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

MIN_GAP_SEC = 600.0
_LAST_REPORT: dict[str, float] = {}


STATE_FILE = "sync_locked.json"  # a file, not a table: it must be writable while the database is locked


def locked_projects(home: Path) -> dict[str, dict[str, str]]:
    """``project -> {since, error}`` for projects whose last YAML sync stopped on a database lock."""
    try:
        data = json.loads((Path(home) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def set_locked(home: Path, project: str, error: str | None) -> None:
    """Record (``error``) or clear (``None``) a project's lock failure. Best effort."""
    state = locked_projects(home)
    if error is None:
        if state.pop(project, None) is None:
            return
    elif project in state:
        return  # keep the first time
    else:
        state[project] = {"since": time.strftime("%Y-%m-%d %H:%M:%S"), "error": error}
    path = Path(home) / STATE_FILE
    try:
        if not state:
            path.unlink(missing_ok=True)
            return
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def describe_locked(state: dict[str, dict[str, str]]) -> str:
    names = ", ".join(f"{name} (since {info.get('since', '?')})" for name, info in sorted(state.items()))
    return f"YAML sync stopped on a database lock: {names}. New or edited YAMLs are not picked up yet."


def thread_stacks() -> str:
    names = {t.ident: t.name for t in threading.enumerate()}
    parts = []
    for ident, frame in sys._current_frames().items():
        stack = "".join(traceback.format_stack(frame, limit=12))
        parts.append(f"--- thread {names.get(ident, ident)}\n{stack}")
    return "".join(parts)


def queue_processes() -> list[str]:
    """``pid name: command`` of the other tq processes (best effort), any of which may hold the lock.

    Reads command lines only. Asking which files a process has open (``open_files``) can hang on Windows.
    """
    import psutil

    found = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        name = str(proc.info.get("name") or "").lower()
        command = " ".join(proc.info.get("cmdline") or [])
        if proc.pid != os.getpid() and name.startswith(("python", "tq", "uv")) and "tq" in command.lower():
            found.append(f"{proc.pid} {name}: {command[:200]}")
    return found


def _write_report(db_file: Path, stacks: str) -> None:
    try:
        others = queue_processes()
        print(
            f"[queue] lock report for {db_file} (own pid {os.getpid()})\n"
            f"other tq processes: {others or 'none seen'}\n{stacks}",
            file=sys.stderr,
            flush=True,
        )
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break the caller
        print(f"[queue] lock report failed: {exc}", file=sys.stderr)


def report_lock(db_file: Path) -> threading.Thread | None:
    """Start one report unless one ran recently. Stacks are taken now, while the holder may still be at work."""
    now = time.monotonic()
    last = _LAST_REPORT.get(str(db_file))
    if last is not None and now - last < MIN_GAP_SEC:
        return None
    _LAST_REPORT[str(db_file)] = now
    thread = threading.Thread(target=_write_report, args=(db_file, thread_stacks()), name="lock-report", daemon=True)
    thread.start()
    return thread
