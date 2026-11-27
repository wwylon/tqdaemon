"""scripts/select_tests.py picks the tests that import a changed module (pre-commit gate)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "select_tests.py"
spec = importlib.util.spec_from_file_location("select_tests", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def _tests(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def test_import_forms_are_matched(tmp_path: Path) -> None:
    d = _tests(
        tmp_path,
        {
            "test_a.py": "from tqdaemon.yaml_sync import _sync_project\n",
            "test_b.py": "import tqdaemon.yaml_sync as ys\n",
            "test_c.py": "from tqdaemon import yaml_sync, messages\n",
            "test_d.py": "from tqdaemon.web.handler import Handler\n",
            "test_e.py": "from tqdaemon.web import handler\n",
            "test_f.py": "from tqdaemon.yaml_syncer import x\n",  # a different module with the same prefix
        },
    )
    assert mod.select(["tqdaemon/yaml_sync.py"], d) == ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]
    assert mod.select(["tqdaemon/web/handler.py"], d) == ["tests/test_d.py", "tests/test_e.py"]


def test_changed_test_selects_itself_and_unknown_sources_select_nothing(tmp_path: Path) -> None:
    d = _tests(tmp_path, {"test_a.py": "from tqdaemon.messages import emit\n"})
    assert mod.select(["tests/test_zzz.py"], d) == ["tests/test_zzz.py"]
    assert mod.select(["scripts/ci.ps1", "README.md"], d) == []
    assert mod.select(["tqdaemon/messages.py", "tests/test_zzz.py"], d) == ["tests/test_a.py", "tests/test_zzz.py"]


def test_selection_for_a_real_module_is_not_empty() -> None:
    assert "tests/test_messages.py" in mod.select(["tqdaemon/messages.py"])


def test_the_commit_hook_uses_the_selector_and_there_is_a_single_hook_system() -> None:
    root = Path(__file__).resolve().parent.parent
    hook = (root / ".githooks" / "pre-commit").read_text(encoding="utf-8")
    assert "scripts/select_tests.py" in hook
    assert not (root / ".pre-commit-config.yaml").exists()  # two hook systems disagreed about what a commit checks
