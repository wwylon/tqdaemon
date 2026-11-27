"""F-339: hold durations are finite, positive and bounded - HTTP, CLI and MCP share one parser."""

from __future__ import annotations

import pytest

from tqdaemon.mutations import MAX_HOLD_SEC, parse_hold_seconds


@pytest.mark.parametrize("raw", ["inf", "-inf", "nan", "Infinity", "0", "-5", "abc", MAX_HOLD_SEC + 1])
def test_bad_durations_are_rejected(raw) -> None:
    _value, err = parse_hold_seconds(raw)
    assert err


@pytest.mark.parametrize(
    ("raw", "expected"), [(None, 600.0), ("", 600.0), ("90", 90.0), (3600, 3600.0), (MAX_HOLD_SEC, MAX_HOLD_SEC)]
)
def test_good_durations(raw, expected) -> None:
    assert parse_hold_seconds(raw) == (expected, None)


def test_cli_hold_rejects_infinity(capsys) -> None:
    from pathlib import Path

    from tqdaemon.cli import _cmd_hold

    assert _cmd_hold(Path("."), ["p/t", "--for", "inf"]) == 1
    assert "finite" in capsys.readouterr().out


def test_mcp_hold_rejects_nan(tmp_path) -> None:
    from tqdaemon.mcp_server import _hold_task

    with pytest.raises(ValueError, match="duration_sec"):
        _hold_task(tmp_path, {"project": "p", "task_id": "t", "duration_sec": "nan"})
