"""Leave a trace in daemon.log when the daemon process ends, whatever ends it from inside."""

from __future__ import annotations

import faulthandler
import os
import sys
import time
import traceback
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


def run_and_exit(main: Callable[[], int]) -> None:
    """Run ``main`` and end the process at once, whatever other threads still do.

    A normal interpreter exit waits for every thread-pool thread. One open web page (a live-updates connection)
    kept a stopped daemon alive for hours, holding the web port, so no new daemon could start (2026-12-23).
    """
    code: object = 1
    try:
        code = main()
    except SystemExit as exc:
        code = exc.code
        if code is not None and not isinstance(code, int):
            print(code, file=sys.stderr)
            code = 1
    except BaseException:  # noqa: BLE001 - reported here because os._exit skips the interpreter's own report
        traceback.print_exc()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError, AttributeError):
            pass
    os._exit(int(code or 0))  # type: ignore[call-overload]
