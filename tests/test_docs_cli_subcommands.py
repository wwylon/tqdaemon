"""Wave 8: every `a|b|c` subcommand in the CLI help appears in docs/operators/cli.md (scripts/check_docs.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_docs.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_docs_script", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cli_subcommands_are_documented() -> None:
    assert _load().check_cli_subcommands() == []


def test_the_check_notices_a_missing_subcommand(monkeypatch) -> None:
    mod = _load()
    from tqdaemon import cli

    monkeypatch.setattr(cli, "__doc__", "  tq messages list|check|brand-new-sub   x\n")
    errors = mod.check_cli_subcommands()
    assert errors == ["docs/operators/cli.md: `tq messages brand-new-sub` is in the CLI help but not in its table row"]
