"""Content cache is opt-in (cache: content) and an explicit retry always runs (globeflo, 2026-12-21)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.helpers.rows import add_run, add_task
from tqdaemon.content_cache import compute_content_fingerprint, try_content_cache_skip
from tqdaemon.db import claim_task_running, open_db, retry_task
from tqdaemon.taskspec import _parse_cache


def _green_with_matching_fp(conn, tmp_path: Path, **cols) -> None:
    add_task(conn, "p", "t", status="queued", idempotent=1, **cols)
    row = conn.execute("SELECT * FROM tasks WHERE task_id = 't'").fetchone()
    rid = add_run(conn, "p", "t", status="completed", link=False)
    conn.execute(
        "UPDATE runs SET content_fingerprint = ? WHERE run_id = ?", (compute_content_fingerprint(tmp_path, row), rid)
    )
    conn.commit()


def test_idempotent_alone_is_not_skipped(tmp_path) -> None:
    conn = open_db(tmp_path / "q.db")
    _green_with_matching_fp(conn, tmp_path)
    assert try_content_cache_skip(conn, "p", "t", root=tmp_path) is None


def test_opted_in_task_is_skipped(tmp_path) -> None:
    conn = open_db(tmp_path / "q.db")
    _green_with_matching_fp(conn, tmp_path, content_cache=1)
    assert try_content_cache_skip(conn, "p", "t", root=tmp_path) is not None


def test_explicit_retry_runs_then_cache_applies_again(tmp_path) -> None:
    conn = open_db(tmp_path / "q.db")
    _green_with_matching_fp(conn, tmp_path, content_cache=1)
    conn.execute("UPDATE tasks SET status = 'completed' WHERE task_id = 't'")
    conn.commit()
    assert retry_task(conn, "p", "t")
    assert try_content_cache_skip(conn, "p", "t", root=tmp_path) is None  # bypassed once
    assert claim_task_running(conn, "p", "t")
    assert conn.execute("SELECT cache_bypass FROM tasks WHERE task_id = 't'").fetchone()[0] == 0


@pytest.mark.parametrize(
    ("raw", "sem", "expected"),
    [
        ({}, "idempotent", False),
        ({"cache": "off"}, "idempotent", False),
        ({"cache": "content", "idempotent": True}, "idempotent", True),
    ],
)
def test_parse_cache(raw, sem, expected) -> None:
    assert _parse_cache(raw, Path("t.yaml"), sem) is expected


def test_cache_content_needs_idempotent() -> None:
    with pytest.raises(ValueError, match="needs idempotent"):
        _parse_cache({"cache": "content"}, Path("t.yaml"), "at_least_once")


def test_bad_cache_value_rejected() -> None:
    with pytest.raises(ValueError, match="cache must be"):
        _parse_cache({"cache": "always", "idempotent": True}, Path("t.yaml"), "idempotent")
