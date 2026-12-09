"""Ask a daemon to shut down cleanly where a signal cannot reach it (Windows).

The Windows daemon has no console, so CTRL_BREAK does not arrive and ``os.kill`` terminates it at once. Instead the CLI
writes the daemon's pid into ``daemon.stop``; the daemon removes the file as the acknowledgement and runs its normal
shutdown.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

ACK_WAIT_SEC = 10.0
POLL_SEC = 1.0


def request_path(home: Path) -> Path:
    return home / "daemon.stop"


def ask_to_stop(home: Path, pid: int, *, timeout_sec: float = ACK_WAIT_SEC) -> bool:
    """True once daemon ``pid`` acknowledged. False (request withdrawn) when it did not: an older or hung daemon."""
    path = request_path(home)
    try:
        path.write_text(str(pid), encoding="ascii")
    except OSError:
        return False
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if not path.exists():
            return True
        time.sleep(0.1)
    try:
        path.unlink()
    except FileNotFoundError:
        return True  # acknowledged just now
    except OSError:
        pass
    return False


def take_request(home: Path, pid: int) -> bool:
    """Remove a pending request; True when it was meant for ``pid`` (one for an earlier daemon is just dropped)."""
    path = request_path(home)
    try:
        wanted = path.read_text(encoding="ascii").strip()
        if not wanted:
            return False  # still being written
        path.unlink()
    except (OSError, ValueError):
        return False
    return wanted == str(pid)


def watch(home: Path, on_stop: Callable[[], None], *, poll_sec: float = POLL_SEC) -> threading.Thread:
    """Call ``on_stop`` once when this process is asked to stop. Runs on its own thread, so a busy tick cannot delay it."""

    def _poll() -> None:
        while not take_request(home, os.getpid()):
            time.sleep(poll_sec)
        on_stop()

    thread = threading.Thread(target=_poll, name="stop-request", daemon=True)
    thread.start()
    return thread
