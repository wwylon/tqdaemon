"""Host sleep inhibit + Windows power-event listener (complements F-001 clock-jump reclaim)."""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_AWAYMODE_REQUIRED = 0x00000040  # prevents away-mode / connected-standby sleep
_inhibiting = False
_inhibit_thread_id: int | None = None  # C-009: SetThreadExecutionState is per-thread


def set_prevent_sleep(enable: bool) -> bool:
    """Request OS keep the system awake while True. Returns whether applied.

    Windows: the execution state is per-thread (MSDN). Call from the same thread
    that enabled it when clearing; a mismatch logs a warning and still attempts clear.
    """
    global _inhibiting, _inhibit_thread_id
    if os.name != "nt":
        _inhibiting = False
        _inhibit_thread_id = None
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        tid = threading.get_ident()
        if enable:
            flags = _ES_CONTINUOUS | _ES_SYSTEM_REQUIRED | _ES_AWAYMODE_REQUIRED
            kernel32.SetThreadExecutionState(flags)
            _inhibiting = True
            _inhibit_thread_id = tid
            return True
        if _inhibit_thread_id is not None and _inhibit_thread_id != tid:
            print(
                f"[queue] warn: prevent_sleep clear from thread {tid} "
                f"(set on {_inhibit_thread_id}); state may already have dropped",
                file=sys.stderr,
            )
        kernel32.SetThreadExecutionState(_ES_CONTINUOUS)
        _inhibiting = False
        _inhibit_thread_id = None
        return True
    except (AttributeError, OSError) as exc:
        print(f"[queue] warn: prevent_sleep failed: {exc}", file=sys.stderr)
        _inhibiting = False
        _inhibit_thread_id = None
        return False


@dataclass
class HostSleepState:
    """Mutable host-sleep flags shared between the power listener and the tick loop."""

    sleeping: bool = False
    suspended_at: float = 0.0


def power_listener_main(
    home: Path,
    active_runs: dict,
    host: HostSleepState,
    hw_refresh_now: Any,
    *,
    ts: Callable[[], str] | None = None,
    task_key: Callable[[str, str], str] | None = None,
) -> None:
    """Windows power-event listener: drain local runs on suspend, refresh hardware on resume.

    C-009: lives in ``power.py`` (was embedded in ``daemon.py``).
    """
    if sys.platform != "win32":
        return

    def _stamp() -> str:
        if ts is not None:
            return ts()
        return time.strftime("%Y-%m-%d %H:%M:%S")

    import ctypes
    import ctypes.wintypes

    user32 = ctypes.windll.user32
    WM_POWERBROADCAST = 0x0218
    PBT_APMSUSPEND = 4
    PBT_APMRESUMESUSPEND = 7
    PBT_APMRESUMEAUTOMATIC = 18

    # 64-bit Windows: WPARAM/LPARAM are pointer-sized; use c_int64 to avoid overflow
    WNDPROCTYPE = ctypes.WINFUNCTYPE(
        ctypes.c_int64,
        ctypes.wintypes.HWND,
        ctypes.c_uint,
        ctypes.c_int64,
        ctypes.c_int64,
    )

    def _wndproc(hwnd, msg, wparam, lparam):
        if msg == WM_POWERBROADCAST:
            if wparam == PBT_APMSUSPEND:
                host.sleeping = True
                host.suspended_at = time.time()
                print(
                    f"[queue] {_stamp()} power: host suspend detected — draining {len(active_runs)} local run(s)",
                    flush=True,
                )
                for key in list(active_runs.keys()):
                    try:
                        from tqdaemon.db import write_control_action

                        write_control_action(home, key[0], key[1], "suspend")
                    except OSError as exc:
                        label = task_key(*key) if task_key else f"{key[0]}/{key[1]}"
                        print(f"[queue] {_stamp()} warn: suspend drain {label}: {exc}", file=sys.stderr)
            elif wparam in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC):
                slept = time.time() - host.suspended_at if host.suspended_at else 0.0
                host.sleeping = False
                host.suspended_at = 0.0
                hw_refresh_now.set()
                if slept > 0:
                    print(
                        f"[queue] {_stamp()} power: host resumed after {slept:.0f}s",
                        flush=True,
                    )
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    user32.DefWindowProcW.restype = ctypes.c_int64
    user32.DefWindowProcW.argtypes = [ctypes.wintypes.HWND, ctypes.c_uint, ctypes.c_int64, ctypes.c_int64]
    wndproc_cb = WNDPROCTYPE(_wndproc)
    try:
        WNDCLASS = type(
            "WNDCLASS",
            (ctypes.Structure,),
            {
                "_fields_": [
                    ("style", ctypes.c_uint),
                    ("lpfnWndProc", WNDPROCTYPE),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", ctypes.wintypes.HMODULE),
                    ("hIcon", ctypes.wintypes.HANDLE),
                    ("hCursor", ctypes.wintypes.HANDLE),
                    ("hbrBackground", ctypes.wintypes.HANDLE),
                    ("lpszMenuName", ctypes.wintypes.LPCWSTR),
                    ("lpszClassName", ctypes.wintypes.LPCWSTR),
                ]
            },
        )
        wc = WNDCLASS()
        wc.lpfnWndProc = wndproc_cb
        wc.lpszClassName = "TQPowerListener"
        user32.RegisterClassW(ctypes.byref(wc))
        hwnd = user32.CreateWindowExW(0, "TQPowerListener", "TQPowerListener", 0, 0, 0, 0, 0, None, None, None, None)
        if hwnd:
            msg = ctypes.wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
    except Exception as exc:  # noqa: BLE001 - Win32 power listener thread must not crash the daemon
        print(f"[queue] {_stamp()} warn: power listener failed to start: {exc}", file=sys.stderr)
