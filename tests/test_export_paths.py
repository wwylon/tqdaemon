"""Tests must not depend on files the public export leaves out (the 0.14.2 dry run failed on one).

Every repo-root path a test builds (``ROOT / "x"``, ``Path(__file__).resolve().parent.parent / "x"``) must be exported
by ``publish.manifest.yaml`` (allow list or overlay target), unless the enclosing function guards it with
``is_file()`` / ``exists()`` / a skip. The manifest itself is private, so this runs only in the private checkout.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "publish.manifest.yaml"
ROOT_PATH = re.compile(r"""(?:\bROOT|\bREPO_ROOT|\.parent\.parent|\.parents\[1\])((?:\s*/\s*["'][^"'/]+["'])+)""")
SEGMENT = re.compile(r"""["']([^"']+)["']""")
GUARD = re.compile(r"is_file\(\)|exists\(\)|skip")


def _exported(manifest: dict) -> tuple[list[str], set[str]]:
    allow = [str(a) for a in manifest.get("allow") or []]
    overlays = {str(o["to"]) for o in manifest.get("overlays") or []}
    return allow, overlays


def _is_exported(rel: str, allow: list[str], overlays: set[str]) -> bool:
    if rel in overlays:
        return True
    rel = rel.rstrip("/")
    return any(
        rel == a.rstrip("/") or rel.startswith(a.rstrip("/") + "/") or a.startswith(rel + "/")  # partly exported dir
        for a in allow
    )


def test_unguarded_private_file_is_caught() -> None:
    allow, overlays = ["tests/", "scripts/ci.ps1"], {"AGENTS.md"}
    assert not _is_exported("publish.manifest.yaml", allow, overlays)
    assert _is_exported("tests/x.py", allow, overlays)
    assert _is_exported("scripts", allow, overlays)
    assert _is_exported("AGENTS.md", allow, overlays)
    assert not _is_exported("scripts/pack_code.py", allow, overlays)


def _function_spans(tree: ast.AST) -> list[tuple[int, int]]:
    return [
        (n.lineno, n.end_lineno or n.lineno)
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
    ]


def unexported_paths(root: Path = ROOT) -> list[str]:
    allow, overlays = _exported(yaml.safe_load(MANIFEST.read_text(encoding="utf-8")))
    bad: list[str] = []
    for test in sorted((root / "tests").glob("*.py")):
        if test.name == Path(__file__).name:
            continue
        text = test.read_text(encoding="utf-8")
        lines = text.splitlines()
        spans = _function_spans(ast.parse(text))
        for no, line in enumerate(lines, 1):
            for m in ROOT_PATH.finditer(line):
                rel = "/".join(SEGMENT.findall(m.group(1)))
                if _is_exported(rel, allow, overlays):
                    continue
                span = [s for s in spans if s[0] <= no <= s[1]]
                body = "\n".join(lines[span[-1][0] - 1 : span[-1][1]]) if span else line
                if not GUARD.search(body):
                    bad.append(f"{test.name}:{no}: {rel}")
    return bad


@pytest.mark.skipif(not MANIFEST.is_file(), reason="publish manifest is private (not in the public export)")
def test_tests_only_read_exported_files() -> None:
    assert unexported_paths() == []
