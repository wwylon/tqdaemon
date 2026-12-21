"""tq list --json shows a task's auto_retry_on_cap / max_auto_retries; tq patch can change them."""

from __future__ import annotations

import pytest

from tests.helpers.rows import add_task
from tqdaemon._cli_task import _list_fetch_rows
from tqdaemon.db import open_db
from tqdaemon.yaml_patch import patch_task_yaml


def test_patch_sets_retry_keys(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text("task_id: t\ncommand: python\nauto_retry_on_cap: false\n", encoding="utf-8")
    applied = patch_task_yaml(p, {"auto_retry_on_cap": True, "max_auto_retries": 16})
    assert applied == ["auto_retry_on_cap", "max_auto_retries"]
    text = p.read_text(encoding="utf-8")
    assert "auto_retry_on_cap: true" in text
    assert "max_auto_retries: 16" in text


def test_patch_rejects_non_bool_retry_flag(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text("task_id: t\n", encoding="utf-8")
    with pytest.raises(ValueError, match="auto_retry_on_cap must be a boolean"):
        patch_task_yaml(p, {"auto_retry_on_cap": "yes"})


def test_list_json_reads_retry_columns(tmp_path):
    conn = open_db(tmp_path / "q.db")
    add_task(conn, auto_retry_on_cap=1, max_auto_retries=16)
    conn.commit()
    rows, _ = _list_fetch_rows(conn, "p")
    assert rows[0]["auto_retry_on_cap"] == 1
    assert rows[0]["max_auto_retries"] == 16
