"""scripts/ci_select.py: skip unchanged runs, narrow module-only changes, run everything otherwise."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import ci_select  # noqa: E402


def _tree(tmp_path: Path) -> Path:
    (tmp_path / "tqdaemon").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tqdaemon" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tqdaemon" / "b.py").write_text("y = 1\n", encoding="utf-8")
    (tmp_path / "tests" / "test_a.py").write_text("from tqdaemon import a\n", encoding="utf-8")
    (tmp_path / "tests" / "test_b.py").write_text("import tqdaemon.b\n", encoding="utf-8")
    (tmp_path / "uv.lock").write_text("lock\n", encoding="utf-8")
    return tmp_path


def test_no_baseline_runs_everything(tmp_path: Path) -> None:
    assert ci_select.plan("full", _tree(tmp_path))["mode"] == "full"


def test_unchanged_inputs_skip(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    ci_select.record("full", root)
    assert ci_select.plan("full", root)["mode"] == "skip"
    assert ci_select.plan("fast", root)["mode"] == "full"  # baselines are per lane


def test_line_endings_do_not_count_as_a_change(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    ci_select.record("full", root)
    (root / "tqdaemon" / "a.py").write_bytes(b"x = 1\r\n")
    assert ci_select.plan("full", root)["mode"] == "skip"


def test_module_change_runs_its_tests_and_last_failures(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    ci_select.record("full", root)
    (root / "tqdaemon" / "a.py").write_text("x = 2\n", encoding="utf-8")
    cache = root / ".pytest_cache" / "v" / "cache"
    cache.mkdir(parents=True)
    (cache / "lastfailed").write_text(json.dumps({"tests/test_b.py::test_x": True}), encoding="utf-8")
    got = ci_select.plan("full", root)
    assert got["mode"] == "partial"
    assert got["tests"] == ["tests/test_a.py", "tests/test_b.py"]


def test_dependency_or_deleted_module_runs_everything(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    ci_select.record("full", root)
    (root / "uv.lock").write_text("lock2\n", encoding="utf-8")
    assert ci_select.plan("full", root)["mode"] == "full"
    ci_select.record("full", root)
    (root / "tqdaemon" / "b.py").unlink()
    assert ci_select.plan("full", root)["mode"] == "full"


def test_deleted_test_needs_nothing(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    ci_select.record("full", root)
    (root / "tests" / "test_b.py").unlink()
    assert ci_select.plan("full", root)["mode"] == "skip"
