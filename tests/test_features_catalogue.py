"""docs/features.yaml is the single source of the feature catalogue (docs/features.md + README table)."""

from __future__ import annotations

import re

from tqdaemon import __version__
from tqdaemon import features_catalogue as fc

_CHANGELOG = fc.ROOT / "CHANGELOG.md"


def test_catalogue_is_valid() -> None:
    assert fc.problems(fc.load(), current_version=__version__) == []


def test_generated_files_are_current() -> None:
    for path, text in fc.outputs(__version__).items():
        assert path.read_text(encoding="utf-8") == text, f"{path.name} is stale: run python scripts/build_docs.py"


def test_current_version_changes_are_listed() -> None:
    """A release that adds something must say so in the catalogue (or mark the changelog `features: none`)."""
    log = _CHANGELOG.read_text(encoding="utf-8")
    m = re.search(rf"(?ms)^## \[{re.escape(__version__)}\][^\n]*\n(.*?)(?=^## \[|\Z)", log)
    if m is None:
        return  # unreleased version header: nothing to compare yet
    added = re.search(r"(?ms)^### Added\n(.*?)(?=^### |\Z)", m.group(1))
    if added is None or "features: none" in m.group(1):
        return
    listed = [f for f in fc.load()["features"] if str(f.get("since") or "") == __version__]
    assert listed, (
        f"CHANGELOG {__version__} has an Added section but docs/features.yaml has no entry with since: {__version__}"
    )


def test_problems_detects_bad_entries() -> None:
    bad = {
        "groups": ["A"],
        "features": [{"id": "x", "group": "B", "title": "t", "pitch": "p", "doc": "docs/nope.md", "since": "99.0.0"}],
    }
    msgs = " ".join(fc.problems(bad, current_version="0.13.0"))
    assert "not in groups" in msgs and "does not exist" in msgs and "newer than" in msgs


def test_readme_block_requires_markers() -> None:
    import pytest

    with pytest.raises(ValueError):
        fc.apply_readme("no markers here", "x")
