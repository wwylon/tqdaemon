"""Every MCP tool is listable on directories such as Glama: title, four hints, guidance, described parameters."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tqdaemon import mcp_server
from tqdaemon.mcp_tool_meta import _GUIDANCE, _HINTS

ROOT = Path(__file__).resolve().parents[1]
_HINT_KEYS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")


def test_every_tool_has_title_and_all_four_hints() -> None:
    for tool in mcp_server.TOOLS:
        ann = tool.get("annotations") or {}
        assert tool.get("title"), tool["name"]
        assert all(isinstance(ann.get(k), bool) for k in _HINT_KEYS), tool["name"]
        assert not (ann["readOnlyHint"] and ann["destructiveHint"]), tool["name"]


def test_metadata_tables_name_exactly_the_tools() -> None:
    names = {t["name"] for t in mcp_server.TOOLS}
    assert set(_HINTS) == names
    assert set(_GUIDANCE) == names


def test_descriptions_say_when_to_use_and_drop_legacy_ids() -> None:
    for tool in mcp_server.TOOLS:
        desc = tool["description"]
        assert re.search(r"\bUse this\b|\bSame as\b", desc), tool["name"]
        assert not re.match(r"^(W\d|C\d|M\d|Wave [A-Z]):", desc), tool["name"]


def test_every_parameter_is_described() -> None:
    missing = [
        f"{t['name']}.{p}"
        for t in mcp_server.TOOLS
        for p, spec in ((t.get("inputSchema") or {}).get("properties") or {}).items()
        if not spec.get("description")
    ]
    assert not missing, missing


def test_glama_json_is_exported_with_a_maintainer() -> None:
    data = json.loads((ROOT / "glama.json").read_text(encoding="utf-8"))
    assert data["maintainers"]
    manifest = ROOT / "publish.manifest.yaml"
    if manifest.is_file():  # private only; the public export has no manifest
        assert "  - glama.json" in manifest.read_text(encoding="utf-8")
