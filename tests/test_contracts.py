"""C-051: operation contracts drive MCP schemas (and seed OpenAPI/CLI)."""

from __future__ import annotations

from tqdaemon.contracts import CONTRACTS, apply_contracts_to_tools, openapi_paths
from tqdaemon.mcp_server import TOOLS


def test_contracted_mcp_tools_match_live_tools() -> None:
    by_name = {t["name"]: t for t in TOOLS}
    for name, contract in CONTRACTS.items():
        assert name in by_name, f"contract {name} missing from MCP TOOLS"
        live = by_name[name]["inputSchema"]
        gen = contract.mcp_input_schema()
        assert live["properties"].keys() == gen["properties"].keys()
        assert set(live.get("required") or []) == set(gen.get("required") or [])


def test_validate_args_required() -> None:
    c = CONTRACTS["submit_task"]
    assert c.validate_args({}) == ["missing required field: project", "missing required field: yaml_text"]
    assert c.validate_args({"project": "p", "yaml_text": "task_id: t\n"}) == []


def test_wait_mode_enum() -> None:
    c = CONTRACTS["wait_for_task"]
    assert c.validate_args({"mode": "both"}) == ["mode must be one of ['all', 'any']"]


def test_apply_contracts_preserves_uncontracted() -> None:
    tools = [
        {"name": "capacity", "description": "x", "inputSchema": {"type": "object", "properties": {}}},
        {
            "name": "task_result",
            "description": "stale",
            "inputSchema": {"type": "object", "properties": {"project": {"type": "string"}}},
        },
    ]
    out = apply_contracts_to_tools(tools)
    by = {t["name"]: t for t in out}
    assert by["capacity"]["description"] == "x"
    assert set(by["task_result"]["inputSchema"]["required"]) == {"project", "task_id"}


def test_openapi_paths_include_http_contracts() -> None:
    paths = openapi_paths()
    assert "/api/plan" in paths and "get" in paths["/api/plan"]
    assert paths["/api/cli/add"]["post"]["operationId"] == "submit_task"
