"""F-254: shared SQLite write-transaction helpers."""

from __future__ import annotations

import logging
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from types import FrameType

_log = logging.getLogger(__name__)


def _caller() -> str:
    """file:line of the code that entered write_transaction (skips contextlib frames)."""
    f: FrameType | None = sys._getframe(2)
    while f is not None and f.f_code.co_filename.endswith("contextlib.py"):
        f = f.f_back
    return f"{f.f_code.co_filename}:{f.f_lineno}" if f is not None else "?"


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE; commit on success; rollback on error.

    A caller that still holds an open transaction has its pending writes committed first
    (never silently rolled back), with a warning naming the call site so it can be fixed.
    """
    if conn.in_transaction:
        _log.warning("write_transaction: committing a caller's open transaction first (%s)", _caller())
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    else:
        if conn.in_transaction:
            conn.commit()


def rollback_quietly(conn: sqlite3.Connection) -> None:
    """Roll back after a failure without masking the original error (a dead connection may raise)."""
    try:
        conn.rollback()
    except sqlite3.Error:
        pass
