"""Ratchets (audit round 4, Wave 8): code-health numbers that must not get worse. See scripts/ratchets.json."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "tqdaemon"
LIMITS = json.loads((ROOT / "scripts" / "ratchets.json").read_text(encoding="utf-8"))


def _py_files():
    return [p for p in PKG.rglob("*.py") if "static" not in p.parts]


def _count(pattern: str) -> int:
    rx = re.compile(pattern, re.M)
    return sum(len(rx.findall(p.read_text(encoding="utf-8"))) for p in _py_files())


def test_mypy_covers_at_least_as_many_files() -> None:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    files = cfg["tool"]["mypy"]["files"]
    assert len(files) == len(set(files)), "duplicate entries in [tool.mypy] files"
    assert all((ROOT / f).is_file() for f in files), "a mypy file no longer exists"
    assert len(files) >= LIMITS["mypy_files_min"], (
        f"mypy covers {len(files)} files, ratchet is {LIMITS['mypy_files_min']}"
    )


def test_complexity_waivers_do_not_grow() -> None:
    n = _count(r"noqa: C901")
    assert n <= LIMITS["c901_noqa_max"], (
        f"{n} `noqa: C901` waivers (ratchet {LIMITS['c901_noqa_max']}); split the function"
    )
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert cfg["tool"]["ruff"]["lint"]["mccabe"]["max-complexity"] <= LIMITS["ruff_max_complexity_max"]


def test_function_level_imports_do_not_grow() -> None:
    n = _count(r"^[ \t]+from tqdaemon[.\w]* import")
    assert n <= LIMITS["function_level_tqdaemon_imports_max"], (
        f"{n} function-level `from tqdaemon... import` (ratchet {LIMITS['function_level_tqdaemon_imports_max']}); "
        "import at module level unless a real cycle forces it"
    )


def test_inline_json_loads_of_db_rows_do_not_grow() -> None:
    n = _count(r"json\.loads\((?:row|r)\[")
    assert n <= LIMITS["inline_json_loads_row_max"], (
        f"{n} inline json.loads(row[...]) (ratchet {LIMITS['inline_json_loads_row_max']}); use jsonutil.parse_json_*"
    )


def test_long_functions_do_not_grow() -> None:
    """Wave G: functions over 150 lines (split one, then lower the number)."""
    import ast

    sizes = {
        f"{p.name}:{node.name}": node.end_lineno - node.lineno + 1
        for p in _py_files()
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    longest = max(sizes, key=lambda name: sizes[name])
    limit = LIMITS["longest_function_lines_max"]
    assert sizes[longest] <= limit, f"{longest} has {sizes[longest]} lines (ratchet {limit}); split it"
    n = sum(size > 150 for size in sizes.values())
    assert n <= LIMITS["functions_over_150_lines_max"], (
        f"{n} functions over 150 lines (ratchet {LIMITS['functions_over_150_lines_max']})"
    )


def test_broad_excepts_do_not_grow() -> None:
    n = _count(r"except Exception\b")
    limit = LIMITS["broad_except_max"]
    assert n <= limit, f"{n} `except Exception` (ratchet {limit}); catch what the call can raise"


def test_global_statements_do_not_grow() -> None:
    """Wave G: `global` hides module state from the cache registry; prefer a registered container."""
    import ast

    n = sum(
        isinstance(node, ast.Global) for p in _py_files() for node in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
    )
    assert n <= LIMITS["global_statements_max"], f"{n} `global` statements (ratchet {LIMITS['global_statements_max']})"


def test_relative_function_level_imports_do_not_grow() -> None:
    """Wave G: the `from tqdaemon...` ratchet missed `from .x import` and `import tqdaemon.x` inside functions."""
    n = _count(r"^[ \t]+(?:from \.[.\w]* import|import tqdaemon\.)")
    limit = LIMITS["relative_or_dotted_function_imports_max"]
    assert n <= limit, f"{n} function-level relative/dotted imports (ratchet {limit})"


def test_hand_written_task_inserts_in_tests_do_not_grow() -> None:
    """Wave G: new tests build rows with tests/helpers/rows.py (add_task / add_run), not raw INSERTs."""
    n = sum(
        len(re.findall(r"INSERT INTO tasks\b", p.read_text(encoding="utf-8")))
        for p in (ROOT / "tests").glob("test_*.py")
        if p.name != "test_ratchets.py"
    )
    limit = LIMITS["test_insert_into_tasks_max"]
    assert n <= limit, f"{n} hand-written `INSERT INTO tasks` in tests (ratchet {limit}); use tests/helpers/rows.py"
