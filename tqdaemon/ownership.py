"""Shared ownership gate for CLI and HTTP mutations."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any


def enforce_ownership(
    conn: sqlite3.Connection,
    proj: str,
    task_id: str,
    *,
    operator: str | None,
    force: bool,
    log_prefix: str = "[queue]",
) -> str | None:
    """Return error message or None. Logs force override when applied.

    F-261: a successful ``force`` transfers attribution — claims to ``operator``
    when set, otherwise clears ``started_by`` so the next mutation is ungated.
    """
    from tqdaemon.db import check_ownership, get_task, transfer_ownership_after_force

    row = get_task(conn, proj, task_id)
    started_by = row["started_by"] if row is not None else None
    err = check_ownership(started_by, operator, force=force)
    if err is not None:
        return err
    if force and started_by and started_by != (operator or ""):
        note = transfer_ownership_after_force(conn, proj, task_id, operator)
        print(
            f"{log_prefix} [force] overriding ownership: {proj}/{task_id} "
            f"started_by='{started_by}', caller='{operator or ''}' ({note})"
        )
    return None


def _qs_first(qs: dict[str, Any], key: str) -> str | None:
    vals = qs.get(key) if qs else None
    if not vals:
        return None
    v = vals[0] if isinstance(vals, (list, tuple)) else vals
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def ownership_from_qs(
    conn: sqlite3.Connection,
    proj: str,
    task_id: str,
    qs: dict[str, Any],
    headers: Mapping[str, str] | None = None,
) -> str | None:
    """HTTP ownership gate: ``?operator=&force=``, with ``X-TQ-Operator`` as fallback.

    Query ``operator`` wins when set (CLI / explicit override). The web UI sends the
    prefs identity as ``X-TQ-Operator`` on every fetch; before F-260 the gate ignored
    that header, so attributed tasks always 403'd from the GUI when prefs were unset
    or when only the header carried the name.
    """
    operator = _qs_first(qs, "operator")
    if not operator and headers is not None:
        # Case-insensitive: BaseHTTPRequestHandler uses email.message.Message.
        raw = None
        try:
            raw = headers.get("X-TQ-Operator")  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001 - header maps vary in tests
            raw = None
        if raw is None:
            for k, v in headers.items():
                if str(k).lower() == "x-tq-operator":
                    raw = v
                    break
        operator = (str(raw).strip() if raw else "") or None
    force_raw = (_qs_first(qs, "force") or "0").lower()
    force = force_raw in ("1", "true", "yes", "on")
    return enforce_ownership(conn, proj, task_id, operator=operator, force=force, log_prefix="[queue]")
