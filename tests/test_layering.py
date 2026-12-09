"""Layering contract (stands in for import-linter, without the extra dependency).

Rules, checked on every import statement in ``tqdaemon/`` (module level and inside functions):

* the leaf modules (``models``, ``_time``, ``jsonutil``, ``errors``) import nothing else from tqdaemon;
* the data and scheduling layer (``db``, ``_db_*``, ``daemon``, ``web/*``) does not import the CLI (``cli``, ``_cli_*``);
* only the web package, the daemon, the MCP server and the CLI import ``tqdaemon.web``.

Existing violations are listed in ``BASELINE``: the list may shrink, never grow.
"""

from __future__ import annotations

import ast
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "tqdaemon"

LEAVES = {"models.py", "_time.py", "jsonutil.py", "errors.py"}
LEAF_MODULES = {"models", "_time", "jsonutil", "errors"}
WEB_ALLOWED = {"daemon.py", "mcp_server.py", "cli.py"}

# (file, rule) pairs that predate the contract. Fix one and delete its row.
BASELINE = {
    ("config_audit.py", "web-import"),
    ("daemon.py", "cli-import"),
    ("usage_track.py", "web-import"),
    ("worker_api.py", "web-import"),
}


def _tops(path: Path) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "tqdaemon":
            parts = node.module.split(".")
            out.add(parts[1] if len(parts) > 1 else "")
            if len(parts) == 1:
                out.update(a.name for a in node.names)
        elif isinstance(node, ast.Import):
            out.update(a.name.split(".")[1] for a in node.names if a.name.startswith("tqdaemon."))
    out.discard("")
    return out


def _is_cli(mod: str) -> bool:
    return mod == "cli" or mod.startswith("_cli")


def _violations() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for path in PKG.rglob("*.py"):
        rel = path.relative_to(PKG).as_posix()
        tops = _tops(path)
        if rel in LEAVES and tops - LEAF_MODULES:
            found.add((rel, "leaf-import"))
        data_layer = rel.startswith(("web/", "_db")) or rel in {"db.py", "daemon.py"}
        if data_layer and any(_is_cli(m) for m in tops):
            found.add((rel, "cli-import"))
        if (
            not rel.startswith("web/")
            and not _is_cli(rel.removesuffix(".py"))
            and rel not in WEB_ALLOWED
            and "web" in tops
        ):
            found.add((rel, "web-import"))
    return found


def test_no_new_layering_violations() -> None:
    new = _violations() - BASELINE
    assert not new, f"new layering violations (see tests/test_layering.py): {sorted(new)}"


def test_baseline_has_no_stale_rows() -> None:
    stale = BASELINE - _violations()
    assert not stale, f"fixed violations still listed in BASELINE, delete them: {sorted(stale)}"
