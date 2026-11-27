"""Wave G: docs/operators/config-reference.md is generated from the config schema and must not drift."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_config_reference_is_current() -> None:
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gen_config_reference.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr


def test_every_config_key_is_in_the_reference() -> None:
    from tqdaemon.config_schema import SCHEMA

    doc = (ROOT / "docs" / "operators" / "config-reference.md").read_text(encoding="utf-8")
    missing = [k for k in SCHEMA if f"`{k}`" not in doc]
    assert not missing, missing
