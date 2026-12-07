"""A column or table added without bumping SCHEMA_VERSION never reaches existing databases.

``open_db`` skips migrations when the stored version equals ``SCHEMA_VERSION`` (0.12.0 and 0.13.0 shipped two new
``tasks`` columns that way, and every sync failed on upgraded installs). The snapshot pins version and columns
together. After a schema change: bump ``SCHEMA_VERSION``, then regenerate with
``TQ_UPDATE_SCHEMA_SNAPSHOT=1 pytest tests/test_schema_snapshot.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from tqdaemon.db import SCHEMA_VERSION, open_db

SNAPSHOT = Path(__file__).parent / "schema_snapshot.json"


def _schema(db) -> dict[str, list[str]]:
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {t: sorted(r[1] for r in db.execute(f"PRAGMA table_info('{t}')")) for t in tables}


def test_schema_change_requires_version_bump(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    current = {"version": SCHEMA_VERSION, "tables": _schema(db)}
    db.close()
    if os.environ.get("TQ_UPDATE_SCHEMA_SNAPSHOT"):
        SNAPSHOT.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    saved = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    if current["tables"] != saved["tables"]:
        assert saved["version"] < SCHEMA_VERSION, "schema changed: bump SCHEMA_VERSION in tqdaemon/migrations.py"
    assert current == saved, "regenerate tests/schema_snapshot.json (see module docstring)"


def test_database_from_version_40_gains_the_new_columns(tmp_path: Path) -> None:
    path = tmp_path / "q.db"
    db = open_db(path)
    db.execute("ALTER TABLE tasks DROP COLUMN expected_duration_sec")
    db.execute("ALTER TABLE tasks DROP COLUMN run_window")
    db.execute("UPDATE config SET value='40' WHERE key='schema_version'")
    db.commit()
    db.close()
    upgraded = open_db(path)
    assert {"expected_duration_sec", "run_window"} <= set(_schema(upgraded)["tasks"])
    upgraded.close()
