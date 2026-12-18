"""The public MCP surface: tools routed to the original handlers; original names still work, flagged deprecated."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tqdaemon import mcp_server
from tqdaemon.mcp_surface import LEGACY_HINTS, PUBLIC_NAMES, route


def test_tools_list_shows_the_public_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TQ_MCP_LEGACY_TOOLS", raising=False)
    tools = mcp_server.listed_tools()
    assert [t["name"] for t in tools] == list(PUBLIC_NAMES)
    assert len(tools) == len(PUBLIC_NAMES)
    for t in tools:
        assert t["title"] and t["annotations"]["openWorldHint"] is False, t["name"]
        assert len(t["description"]) > 60, t["name"]
        for pname, prop in t["inputSchema"]["properties"].items():
            assert prop.get("description"), f"{t['name']}.{pname}"


def test_legacy_names_are_listed_only_on_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TQ_MCP_LEGACY_TOOLS", "1")
    names = [t["name"] for t in mcp_server.listed_tools()]
    assert len(names) == len(set(names)) == len(PUBLIC_NAMES) + len(LEGACY_HINTS)
    assert "diagnose" in names and "inspect_task" in names


def test_every_original_tool_is_reachable_from_the_public_set() -> None:
    originals = {t["name"] for t in mcp_server.TOOLS}
    assert originals - set(PUBLIC_NAMES) == set(LEGACY_HINTS)
    for hint in LEGACY_HINTS.values():
        assert hint.split("(")[0] in PUBLIC_NAMES


@pytest.mark.parametrize(
    ("name", "args", "target"),
    [
        ("submit_task", {"yaml_text": "x"}, "submit_task"),
        ("submit_task", {"yaml_text": "x", "matrix": {"a": [1]}}, "submit_matrix"),
        ("retry_task", {"task_id": "t"}, "retry_task"),
        ("retry_task", {"status": "failed"}, "retry_tasks"),
        ("hold_task", {"action": "unhold"}, "unhold_task"),
        ("inspect_task", {"task_id": "t"}, "diagnose"),
        ("inspect_task", {"task_id": "t", "section": "why"}, "why_not_running"),
        ("inspect_task", {"error_code": "tq.block.ram"}, "explain_error"),
        ("queue_overview", {}, "queue_status"),
        ("queue_overview", {"section": "mine"}, "my_tasks"),
        ("report", {"kind": "usage"}, "agent_usage_summary"),
        ("report", {"kind": "hygiene"}, "report"),
        ("drain_events", {"kind": "messages"}, "drain_messages"),
        ("maintain", {"action": "sync"}, "sync_project"),
        ("validate", {"yaml_text": "x"}, "validate_task_yaml"),
        ("validate", {"project": "p"}, "validate_queue"),
    ],
)
def test_route(name: str, args: dict[str, Any], target: str) -> None:
    got, rest = route(name, args)
    assert got == target
    assert not {"section", "action"} & set(rest)


def test_unknown_selector_is_a_clear_error() -> None:
    with pytest.raises(ValueError, match="use one of"):
        route("queue_overview", {"section": "nope"})


def _call(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, args: dict[str, Any]) -> dict[str, Any]:
    out: list[dict[str, Any]] = []
    monkeypatch.setattr(mcp_server, "_emit", out.append)
    monkeypatch.setattr(mcp_server, "_record_usage", lambda *a, **k: None)
    monkeypatch.setattr(mcp_server, "_finished_since_last_call", lambda home: [])
    mcp_server._run_tool_call(tmp_path, 1, {"name": name, "arguments": args})
    return out[-1]["result"]


def test_public_and_legacy_calls_return_the_same_payload(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    new = _call(monkeypatch, tmp_path, "inspect_task", {"error_code": "tq.block.ram"})
    old = _call(monkeypatch, tmp_path, "explain_error", {"error_code": "tq.block.ram"})
    assert "deprecated" not in new["structuredContent"]
    assert old["structuredContent"].pop("deprecated") == "explain_error is deprecated; use inspect_task(error_code=...)"
    assert new["structuredContent"] == old["structuredContent"]
    assert json.loads(new["content"][0]["text"]) == new["structuredContent"]


def test_routed_call_checks_the_target_tools_required_args(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    res = _call(monkeypatch, tmp_path, "inspect_task", {"section": "why", "project": "p"})
    assert res["isError"] and "task_id" in res["content"][0]["text"]
