"""Every `tq.*` code defined in errors.py has a row in docs/errors.md (the UI labels come from that table)."""

from __future__ import annotations

import re
from pathlib import Path

import tqdaemon.errors as err

ROOT = Path(__file__).resolve().parent.parent


def test_every_error_code_has_a_label() -> None:
    src = (ROOT / "tqdaemon" / "errors.py").read_text(encoding="utf-8")
    doc = (ROOT / "docs" / "errors.md").read_text(encoding="utf-8")
    codes = set(re.findall(r'"(tq\.[a-z_]+\.[a-z_.]+)"', src))
    missing = sorted(c for c in codes if f"`{c}`" not in doc)
    assert not missing, f"add these to docs/errors.md (the web UI shows the raw code otherwise): {missing}"


def test_every_code_constant_is_in_descriptions() -> None:
    """describe() must not fall through to the raw code for known constants (e.g. tq.stop.killed)."""
    codes = {v for k, v in vars(err).items() if k.isupper() and isinstance(v, str) and v.startswith("tq.")}
    missing = sorted(c for c in codes if err.describe(c) == c)
    assert not missing, f"add these to errors._DESCRIPTIONS: {missing}"
