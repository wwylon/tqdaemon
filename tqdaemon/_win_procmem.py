"""Every process's working set and private bytes from one Windows call.

psutil reads memory per process; for a protected process (access denied) it falls back to a full
system snapshot each time, so a host with a few hundred such processes costs seconds of CPU per walk.
``NtQuerySystemInformation(SystemProcessInformation)`` returns the same figures for all processes at
once, without opening any of them. 64-bit Windows only; callers fall back to psutil on None.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys

_SYSTEM_PROCESS_INFORMATION = 5
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
# Offsets in SYSTEM_PROCESS_INFORMATION (x64).
_OFF_NAME_LEN = 56
_OFF_NAME_PTR = 64
_OFF_PID = 80
_OFF_WORKING_SET = 144
_OFF_PAGEFILE = 184  # PagefileUsage = commit charge, what psutil reports as `private`


def available() -> bool:
    return os.name == "nt" and sys.maxsize > 2**32


def snapshot() -> list[tuple[int, str, int, int]] | None:
    """[(pid, name, working_set_bytes, private_bytes)], or None when the call is not available or fails."""
    if not available():
        return None
    try:
        ntdll = ctypes.WinDLL("ntdll")
        query = ntdll.NtQuerySystemInformation
        query.restype = ctypes.c_ulong
        query.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
        size = 1 << 20
        for _ in range(6):
            buf = ctypes.create_string_buffer(size)
            needed = ctypes.c_ulong(0)
            status = query(_SYSTEM_PROCESS_INFORMATION, buf, size, ctypes.byref(needed))
            if status == _STATUS_INFO_LENGTH_MISMATCH:
                size = max(size * 2, needed.value + (64 << 10))
                continue
            if status != 0:
                return None
            break
        else:
            return None
        raw = buf.raw
        base = ctypes.addressof(buf)
        out: list[tuple[int, str, int, int]] = []
        off = 0
        while True:
            nxt = struct.unpack_from("<I", raw, off)[0]
            name_len = struct.unpack_from("<H", raw, off + _OFF_NAME_LEN)[0]
            name_ptr = struct.unpack_from("<Q", raw, off + _OFF_NAME_PTR)[0]
            pid = struct.unpack_from("<Q", raw, off + _OFF_PID)[0]
            ws = struct.unpack_from("<Q", raw, off + _OFF_WORKING_SET)[0]
            priv = struct.unpack_from("<Q", raw, off + _OFF_PAGEFILE)[0]
            name = ""
            if name_ptr and name_len and base <= name_ptr < base + len(raw):
                name = ctypes.wstring_at(name_ptr, name_len // 2)
            out.append((int(pid), name, int(ws), int(priv)))
            if not nxt:
                break
            off += nxt
            if off >= len(raw):
                break
        return out
    except (OSError, AttributeError, ValueError, struct.error):
        return None
