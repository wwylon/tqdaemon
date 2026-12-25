"""Per-slot process lifecycle management with OS-level containment.

Windows: wraps the child in a Job Object so the entire process tree dies
when the job handle is closed (KILL_ON_JOB_CLOSE).

Linux/macOS: starts the child in a new session (new pgid) so kill(-pgid)
reaches all descendants.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time
from typing import Any

if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x0008

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.POINTER(ctypes.c_ulong)),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_int64),
            ("TotalKernelTime", ctypes.c_int64),
            ("ThisPeriodTotalUserTime", ctypes.c_int64),
            ("ThisPeriodTotalKernelTime", ctypes.c_int64),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _CREATE_SUSPENDED = 0x00000004
    _TH32CS_SNAPTHREAD = 0x00000004
    _THREAD_SUSPEND_RESUME = 0x0002
    _JOB_OBJECT_TERMINATE = 0x0008
    _JOB_OBJECT_QUERY = 0x0004
    _JOB_OBJECT_ASSIGN_PROCESS = 0x0001

    class THREADENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ThreadID", wintypes.DWORD),
            ("th32OwnerProcessID", wintypes.DWORD),
            ("tpBasePri", ctypes.c_long),
            ("tpDeltaPri", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
        ]

    def _create_job_object(kill_on_close: bool = True, name: str | None = None) -> wintypes.HANDLE:
        handle = _kernel32.CreateJobObjectW(None, name)
        if not handle:
            raise OSError(f"CreateJobObjectW failed: {ctypes.get_last_error()}")
        if not kill_on_close:
            return handle  # tree containment only; the task outlives the daemon (adopt_on_restart)

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = _kernel32.SetInformationJobObject(
            handle,
            9,  # JobObjectExtendedLimitInformation
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            _kernel32.CloseHandle(handle)
            raise OSError(f"SetInformationJobObject failed: {ctypes.get_last_error()}")
        return handle

    def _assign_to_job(job_handle: wintypes.HANDLE, proc: subprocess.Popen) -> bool:
        proc_handle = _kernel32.OpenProcess(0x1F0FFF, False, proc.pid)
        if not proc_handle:
            return False
        try:
            return bool(_kernel32.AssignProcessToJobObject(job_handle, proc_handle))
        finally:
            _kernel32.CloseHandle(proc_handle)

    _PROCESS_SUSPEND_RESUME = 0x0800
    try:
        _nt_resume = ctypes.WinDLL("ntdll").NtResumeProcess
        _nt_resume.argtypes = [wintypes.HANDLE]
        _nt_resume.restype = ctypes.c_long
        _open_process = ctypes.WinDLL("kernel32", use_last_error=True).OpenProcess
        _open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        _open_process.restype = wintypes.HANDLE
    except (OSError, AttributeError):  # pragma: no cover - ntdll always has it on supported Windows
        _nt_resume = None

    def _resume_process(pid: int) -> None:
        """Resume a CREATE_SUSPENDED child after job assignment.

        One ``NtResumeProcess`` call on the process handle. The fallback walks a snapshot of every thread on the
        host, which took ~1 s per task start (and stalled the scheduler tick) on a busy machine.
        """
        if _nt_resume is not None:
            ph = _open_process(_PROCESS_SUSPEND_RESUME, False, pid)
            if ph:
                try:
                    if _nt_resume(ph) == 0:
                        return
                finally:
                    _kernel32.CloseHandle(ph)
        _resume_by_thread_walk(pid)

    def _resume_by_thread_walk(pid: int) -> None:
        snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
        if snap in (0, -1, 0xFFFFFFFF):
            return
        try:
            entry = THREADENTRY32()
            entry.dwSize = ctypes.sizeof(THREADENTRY32)
            if not _kernel32.Thread32First(snap, ctypes.byref(entry)):
                return
            while True:
                if entry.th32OwnerProcessID == pid:
                    th = _kernel32.OpenThread(_THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                    if th:
                        try:
                            _kernel32.ResumeThread(th)
                        finally:
                            _kernel32.CloseHandle(th)
                if not _kernel32.Thread32Next(snap, ctypes.byref(entry)):
                    break
        finally:
            _kernel32.CloseHandle(snap)


_log = logging.getLogger(__name__)
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CTRL_BREAK_EVENT = 1


def job_name_for_run(run_id: int | None) -> str | None:
    """Stable Windows Job Object name so a restarted daemon can reopen the job."""
    if run_id is None:
        return None
    return f"Local\\tqdaemon-run-{int(run_id)}"


def open_run_job(run_id: int | None) -> Any:
    """Re-open a named Job Object left by a previous daemon (Windows adoptable runs)."""
    if sys.platform != "win32":
        return None
    name = job_name_for_run(run_id)
    if not name:
        return None
    rights = _JOB_OBJECT_TERMINATE | _JOB_OBJECT_QUERY | _JOB_OBJECT_ASSIGN_PROCESS
    handle = _kernel32.OpenJobObjectW(rights, False, name)
    return handle or None


def job_cpu_seconds(guard: Any) -> float | None:
    """CPU-seconds of every process the job ever held, ended ones included (Windows); None where not known."""
    if guard is None or sys.platform != "win32":
        return None
    info = JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
    try:
        ok = _kernel32.QueryInformationJobObject(guard, 1, ctypes.byref(info), ctypes.sizeof(info), None)
    except (ctypes.ArgumentError, OSError):
        return None
    return (info.TotalUserTime + info.TotalKernelTime) / 1e7 if ok else None


def terminate_job(guard: Any) -> None:
    """Terminate + close a Windows Job Object handle (no-op on POSIX / None)."""
    if guard is None or sys.platform != "win32":
        return
    try:
        _kernel32.TerminateJobObject(guard, 1)
    except (AttributeError, OSError):
        pass
    try:
        _kernel32.CloseHandle(guard)
    except (AttributeError, OSError):
        pass


# Windows priority classes (inherited by every descendant the child starts).
# "normal" is explicit: without a class flag a child inherits the daemon's above-normal class.
_PRIORITY_CLASS = {"normal": 0x00000020, "below_normal": 0x00004000, "idle": 0x00000040}
_ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000


def raise_daemon_priority(level: str | None) -> bool:
    """Run the daemon above its tasks (config ``daemon_cpu_priority``), so a busy host still schedules.

    Windows: ABOVE_NORMAL class. POSIX: lowering nice needs privileges, so this is a no-op there (tasks are
    already reniced below the daemon). True when the priority was changed.
    """
    if str(level or "") != "above_normal" or sys.platform != "win32":
        return False
    try:
        import psutil

        psutil.Process().nice(_ABOVE_NORMAL_PRIORITY_CLASS)
        return True
    except Exception:  # noqa: BLE001 - best effort; the daemon still works at normal priority
        _log.debug("could not raise daemon priority", exc_info=True)
        return False


_POSIX_NICE = {"below_normal": 10, "idle": 19}


def priority_creationflags(level: str | None) -> int:
    """Extra ``creationflags`` for a task priority level (Windows); 0 for ``normal``/unknown."""
    if sys.platform != "win32":
        return 0
    return _PRIORITY_CLASS.get(str(level or ""), 0)


def apply_task_priority(popen_kwargs: dict[str, Any], level: str | None) -> dict[str, Any]:
    """Return ``popen_kwargs`` with the task priority applied at spawn time on Windows."""
    extra = priority_creationflags(level)
    if extra:
        popen_kwargs["creationflags"] = int(popen_kwargs.get("creationflags", 0) or 0) | extra
    return popen_kwargs


def lower_priority_after_spawn(pid: int, level: str | None) -> None:
    """POSIX: renice a freshly started child (its later children inherit). Best effort."""
    if sys.platform == "win32":
        return
    inc = _POSIX_NICE.get(str(level or ""), 0)
    if not inc:
        return
    try:
        os.setpriority(os.PRIO_PROCESS, pid, inc)  # type: ignore[attr-defined]
    except (OSError, AttributeError):
        _log.debug("renice of %s failed (best effort)", pid, exc_info=True)


def spawn_with_guard(
    args: list[str],
    *,
    kill_on_close: bool = True,
    cpu_priority: str | None = None,
    run_id: int | None = None,
    **popen_kwargs: Any,
) -> tuple[subprocess.Popen, Any]:
    """Spawn a subprocess with OS-level containment.

    Returns (proc, guard_handle). Pass guard_handle to terminate_guarded().
    On Windows: guard_handle is a Job Object HANDLE (int); with ``kill_on_close`` (default) the
    tree dies when the daemon exits, without it the job only groups the tree for terminate_guarded.
    Adoptable runs use a named job (``run_id``) so a restarted daemon can reopen it.
    On Linux/macOS: guard_handle is the process group id (int).
    """
    apply_task_priority(popen_kwargs, cpu_priority)
    if sys.platform == "win32":
        name = job_name_for_run(run_id)
        job = _create_job_object(kill_on_close, name=name)
        # Suspend until assigned so a fast grandchild cannot escape the job (boss 2026-12-01).
        flags = int(popen_kwargs.get("creationflags", 0) or 0) | _CREATE_SUSPENDED
        popen_kwargs["creationflags"] = flags
        proc = subprocess.Popen(args, **popen_kwargs)  # noqa: S603
        # Console ctrl events can only be aimed at a process *group*; remember whether the child leads one.
        proc._tq_own_group = bool(flags & _CREATE_NEW_PROCESS_GROUP)  # type: ignore[attr-defined]
        assigned = False
        try:
            assigned = _assign_to_job(job, proc)
        except Exception:  # noqa: BLE001 - job assignment is best-effort; the child still runs
            _log.warning(
                "job assignment failed for pid=%s run_id=%s (child still runs)", proc.pid, run_id, exc_info=True
            )
        if not assigned:
            _log.warning(
                "AssignProcessToJobObject failed for pid=%s run_id=%s; stop may miss grandchildren",
                proc.pid,
                run_id,
            )
        try:
            _resume_process(proc.pid)
        except Exception:  # noqa: BLE001 - must not leave the child suspended forever
            _log.warning("resume after job assign failed for pid=%s", proc.pid, exc_info=True)
        return proc, job
    else:
        # New session → new pgid; kill(-pgid) reaches all descendants
        popen_kwargs.setdefault("start_new_session", True)
        proc = subprocess.Popen(args, **popen_kwargs)  # noqa: S603
        lower_priority_after_spawn(proc.pid, cpu_priority)
        pgid = os.getpgid(proc.pid)
        return proc, pgid


def terminate_guarded(
    proc: subprocess.Popen,
    guard: Any,
    graceful_sec: float = 5.0,
) -> None:
    """Terminate the process tree started with spawn_with_guard.

    On Windows: sends Ctrl+Break to the child's own process group (only when it was spawned with
    CREATE_NEW_PROCESS_GROUP), waits, then terminates the Job Object (kills tree).
    On Linux/macOS: sends SIGTERM to the process group, waits, then SIGKILL.
    """
    if sys.platform == "win32":
        # Never send CTRL_C_EVENT: Windows cannot limit it to one group and delivers it to *every*
        # process on the console (it killed pytest / the publish run sharing the terminal).
        if getattr(proc, "_tq_own_group", False):
            try:
                import ctypes as _ctypes

                _ctypes.windll.kernel32.GenerateConsoleCtrlEvent(_CTRL_BREAK_EVENT, proc.pid)
            except (AttributeError, OSError):
                pass
        deadline = time.monotonic() + graceful_sec
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        # Terminate the job (explicitly: a job without kill-on-close survives CloseHandle), then close it.
        terminate_job(guard)
        # Final fallback
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
    else:
        pgid = guard
        # SIGTERM to process group
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, OSError):
            pass
        deadline = time.monotonic() + graceful_sec
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        if proc.poll() is None:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                pass


def close_guard(guard: Any) -> None:
    """Release the guard handle without killing the process (use at finalize)."""
    if guard is None:
        return
    if sys.platform == "win32":
        try:
            import ctypes as _ctypes

            _ctypes.WinDLL("kernel32").CloseHandle(guard)
        except (AttributeError, OSError):
            pass
    # On POSIX, pgid is just an int — nothing to release
