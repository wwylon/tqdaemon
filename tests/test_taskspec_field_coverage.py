"""Code health 2026-12-21 (D11): every task YAML key is stored somewhere or listed here with where it goes.

A new YAML key without a `tasks` column fails this test until it gets a column or a line below.
"""

from __future__ import annotations

from tqdaemon.db import open_db
from tqdaemon.taskspec import _KNOWN_YAML_KEYS

# YAML key -> where its value lives when it has no `tasks` column of the same name.
STORED_ELSEWHERE = {
    "id": "tasks.task_id (alias)",
    "group": "tasks.grp",
    "class": "tasks.task_class",
    "bundle": "tasks.bundle_hash (bundle.hash)",
    "code": "tasks.code_* columns (code.provider, ...)",
    "matrix": "expanded into one task per variant at parse time",
    "cache": "tasks.content_cache (cache: content)",
    "prefer": "tasks.dispatch when dispatch is omitted",
    "dry_run": "env TQ_DRY_RUN=1",
    "site_hooks": "env TQ_SITE_HOOKS=0",
    "cpu_priority": "env TQ_TASK_CPU_PRIORITY",
    "preemptible": "tasks.preempt (JSON)",
    "preempt_mode": "tasks.preempt (JSON)",
    "preempt_min_priority_gap": "tasks.preempt (JSON)",
    "preempt_max_per_day": "tasks.preempt (JSON)",
    "preempt_min_runtime_sec": "tasks.preempt (JSON)",
}


def _columns(tmp_path) -> set[str]:
    conn = open_db(tmp_path / "q.db")
    return {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}


def test_every_yaml_key_is_stored(tmp_path) -> None:
    cols = _columns(tmp_path)
    unmapped = sorted(k for k in _KNOWN_YAML_KEYS if k not in cols and k not in STORED_ELSEWHERE)
    assert not unmapped, f"YAML keys with no tasks column and no STORED_ELSEWHERE line: {unmapped}"


def test_stored_elsewhere_list_has_no_stale_entries(tmp_path) -> None:
    cols = _columns(tmp_path)
    stale = sorted(k for k in STORED_ELSEWHERE if k not in _KNOWN_YAML_KEYS or k in cols)
    assert not stale, f"remove from STORED_ELSEWHERE (no longer a YAML key, or now a column): {stale}"


def test_named_target_columns_exist(tmp_path) -> None:
    cols = _columns(tmp_path)
    for target in ("task_class", "grp", "bundle_hash", "dispatch", "preempt", "env"):
        assert target in cols, target
