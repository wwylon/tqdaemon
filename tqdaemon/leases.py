"""Ad-hoc GPU leases (T-208 / med R2+R4): interactive GPU work admitted by the scheduler, not racing it.

A lease is a VRAM reservation without a task: ``waiting`` until the budget has room, ``active`` while its
holder runs (released explicitly, on TTL expiry, or when the holder pid dies), then ``released`` / ``expired``.
Active leases count against the same VRAM budget as running tasks' declared ``gpu_vram_gib``.
"""

from __future__ import annotations

import os
import socket
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from tqdaemon._time import _now

DEFAULT_TTL_SEC = 900
MAX_TTL_SEC = 24 * 3600


def _holder_host() -> str:
    try:
        return socket.gethostname()[:200]
    except OSError:
        return ""


def _holder_instance() -> str:
    """Stable-ish process instance id (env override for tests / multi-worker)."""
    raw = (os.environ.get("TQ_INSTANCE") or "").strip()
    return (raw or uuid.uuid4().hex)[:64]


def _pid_create_time(pid: int) -> float | None:
    try:
        import psutil

        return float(psutil.Process(int(pid)).create_time())
    except Exception:  # noqa: BLE001 - best-effort fingerprint
        return None


def _pid_alive(pid: int | None, pid_create_time: float | None = None) -> bool:
    if not pid or pid <= 0:
        return True  # no holder pid recorded: only the TTL ends the lease
    try:
        import psutil

        if not psutil.pid_exists(int(pid)):
            return False
        # F-428: PID reuse — require matching create_time when we recorded one.
        if pid_create_time is None:
            return True
        try:
            return abs(float(psutil.Process(int(pid)).create_time()) - float(pid_create_time)) < 1.0
        except Exception:  # noqa: BLE001
            return False
    except Exception:  # noqa: BLE001 - liveness is best-effort; the TTL still bounds the lease
        return True


def create_lease(
    conn: sqlite3.Connection,
    *,
    vram_gib: float,
    ttl_sec: int = DEFAULT_TTL_SEC,
    priority: int = 0,
    holder: str = "",
    pid: int | None = None,
    holder_host: str | None = None,
    holder_instance: str | None = None,
) -> int:
    if not (vram_gib > 0):
        raise ValueError("vram_gib must be > 0")
    ttl = max(1, min(int(ttl_sec), MAX_TTL_SEC))
    ctime = _pid_create_time(int(pid)) if pid and int(pid) > 0 else None
    # C-044: host + instance uuid + create_time fingerprint the holder (not PID alone).
    host = (holder_host if holder_host is not None else _holder_host())[:200]
    inst = (holder_instance if holder_instance is not None else _holder_instance())[:64]
    cur = conn.execute(
        "INSERT INTO gpu_leases (status, vram_gib, ttl_sec, priority, holder, pid, pid_create_time, "
        "holder_host, holder_instance, epoch, created_at) "
        "VALUES ('waiting', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
        (float(vram_gib), ttl, int(priority), holder[:200], pid, ctime, host, inst, _now()),
    )
    conn.commit()
    return int(cur.lastrowid or 0)


def get_lease(conn: sqlite3.Connection, lease_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM gpu_leases WHERE id = ?", (lease_id,)).fetchone()
    return dict(row) if row is not None else None


def list_leases(conn: sqlite3.Connection, *, active_only: bool = True) -> list[dict[str, Any]]:
    where = "WHERE status IN ('waiting','active')" if active_only else ""
    rows = conn.execute(f"SELECT * FROM gpu_leases {where} ORDER BY id DESC LIMIT 200").fetchall()  # noqa: S608
    return [dict(r) for r in rows]


def release_lease(conn: sqlite3.Connection, lease_id: int, *, epoch: int | None = None) -> bool:
    """Release a lease. When *epoch* is set, only that fencing generation may release (C-044)."""
    if epoch is None:
        cur = conn.execute(
            "UPDATE gpu_leases SET status = 'released', released_at = ?, epoch = epoch + 1 "
            "WHERE id = ? AND status IN ('waiting','active')",
            (_now(), lease_id),
        )
    else:
        cur = conn.execute(
            "UPDATE gpu_leases SET status = 'released', released_at = ?, epoch = epoch + 1 "
            "WHERE id = ? AND status IN ('waiting','active') AND epoch = ?",
            (_now(), lease_id, int(epoch)),
        )
    conn.commit()
    return cur.rowcount > 0


def active_vram(conn: sqlite3.Connection) -> float:
    row = conn.execute("SELECT COALESCE(SUM(vram_gib), 0) FROM gpu_leases WHERE status = 'active'").fetchone()
    return float(row[0] or 0.0)


def expire_stale(conn: sqlite3.Connection, *, now: datetime | None = None) -> int:
    """Expire active leases past their TTL or whose holder pid is gone; drop abandoned waiting ones."""
    now = now or datetime.now(UTC)
    n = 0
    rows = conn.execute(
        "SELECT id, status, expires_at, created_at, pid, pid_create_time "
        "FROM gpu_leases WHERE status IN ('waiting','active')"
    ).fetchall()
    for row in rows:
        stale = False
        if row["status"] == "active":
            # F-265: TTL expiry and dead-holder checks apply only to active leases.
            # (Previously `or not _pid_alive` bound loosely and expired waiting rows.)
            ttl_done = bool(row["expires_at"] and datetime.fromisoformat(row["expires_at"]) <= now)
            ctime = row["pid_create_time"] if "pid_create_time" in row.keys() else None
            stale = ttl_done or not _pid_alive(row["pid"], ctime)
        elif row["status"] == "waiting":
            # A waiter nobody has polled for a day is abandoned.
            # Dead create-time pid must not expire a waiting lease early.
            stale = datetime.fromisoformat(row["created_at"]) + timedelta(seconds=MAX_TTL_SEC) <= now
        if stale:
            conn.execute(
                "UPDATE gpu_leases SET status = 'expired', released_at = ? WHERE id = ?",
                (now.isoformat(), row["id"]),
            )
            n += 1
    if n:
        conn.commit()
    return n


def grant_waiting(
    conn: sqlite3.Connection,
    free_vram_gib: float,
    *,
    now: datetime | None = None,
    total_vram_gib: float | None = None,
) -> list[int]:
    """Activate waiting leases (priority desc, then FIFO) while they fit in ``free_vram_gib``.

    F-395: a lease larger than the whole GPU (``total_vram_gib``) can never fit; it is expired instead of
    blocking every lease behind it for a day. Each grant is guarded by ``status = 'waiting'`` so a lease
    released between the SELECT and the UPDATE is not revived.
    """
    now = now or datetime.now(UTC)
    granted: list[int] = []
    free = float(free_vram_gib)
    rows = conn.execute(
        "SELECT id, vram_gib, ttl_sec FROM gpu_leases WHERE status = 'waiting' ORDER BY priority DESC, id ASC"
    ).fetchall()
    changed = False
    for row in rows:
        need = float(row["vram_gib"])
        if total_vram_gib is not None and total_vram_gib > 0 and need > total_vram_gib:
            conn.execute(
                "UPDATE gpu_leases SET status = 'expired', released_at = ? WHERE id = ? AND status = 'waiting'",
                (now.isoformat(), row["id"]),
            )
            changed = True
            continue
        if need > free:
            break  # strict order: a small lease must not overtake the head of the line
        expires = (now + timedelta(seconds=int(row["ttl_sec"]))).isoformat()
        cur = conn.execute(
            "UPDATE gpu_leases SET status = 'active', acquired_at = ?, expires_at = ?, epoch = epoch + 1 "
            "WHERE id = ? AND status = 'waiting'",
            (now.isoformat(), expires, row["id"]),
        )
        changed = True
        if cur.rowcount != 1:
            continue  # released meanwhile: its VRAM stays free
        free -= need
        granted.append(int(row["id"]))
    if changed:
        conn.commit()
    return granted


def process_leases(
    conn: sqlite3.Connection, system_info: dict[str, Any], cfg: dict[str, Any], active_runs: dict
) -> None:
    """Scheduler step: expire stale leases, then grant waiting ones that fit next to running work."""
    from tqdaemon.resources import ResourceBudget, gpu_headroom_gib
    from tqdaemon.rows import row_resources

    try:
        expire_stale(conn)
        if not conn.execute("SELECT 1 FROM gpu_leases WHERE status = 'waiting' LIMIT 1").fetchone():
            return
    except sqlite3.OperationalError:  # locked DB or table missing: lease processing must never stall admission
        return
    budget = ResourceBudget(system_info, cfg)
    declared = 0.0
    for run in active_runs.values():
        row = getattr(run, "task_row", None)
        if row is not None:
            declared += float(row_resources(row).get("gpu_vram_gib", 0.0) or 0.0)
    leased = active_vram(conn)
    # F-271: same C3 headroom as admission seed — max(live, declared+leases), never live+declared.
    free = gpu_headroom_gib(budget, declared_tasks_vram=declared, leased_vram=leased)
    total = float(system_info.get("gpu_vram_gib") or 0.0) or None
    grant_waiting(conn, free, total_vram_gib=total)
