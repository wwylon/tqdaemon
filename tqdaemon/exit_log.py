"""Leave a trace in daemon.log when the daemon process ends, whatever ends it from inside."""

from __future__ import annotations

import faulthandler
import os
import sys
import time
from collections.abc import Callable


def _line(text: str) -> None:
    print(f"[queue] {time.strftime('%Y-%m-%d %H:%M:%S')} {text}", flush=True)


def run_logged[T](body: Callable[[], T]) -> T:
    """Run the daemon ``body``; always log how the process ended.

    A native crash dumps every thread's stack (faulthandler). A log that stops with neither that dump
    nor a "daemon process ending" line means the process was ended from outside.
    """
    try:
        faulthandler.enable(file=sys.stderr, all_threads=True)
    except (OSError, ValueError, AttributeError):  # no real file behind stderr
        pass
    reason = "returned"
    try:
        return body()
    except SystemExit as exc:
        reason = f"exit code {exc.code}"
        raise
    except BaseException as exc:
        reason = f"unhandled {type(exc).__name__}: {exc}"
        raise  # the interpreter prints the traceback
    finally:
        _line(f"daemon process ending pid={os.getpid()} ({reason})")
