"""tq_client.on_suspend / suspend_request: save before the cooperative exit, know the preempt mode."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients" / "python"))
import tq_client as tq  # noqa: E402


@pytest.fixture
def control(tmp_path: Path, monkeypatch):
    path = tmp_path / "ctl.json"
    monkeypatch.setenv("TQ_CONTROL_FILE", str(path))
    monkeypatch.setattr(tq, "_ON_SUSPEND", [])
    return path


def test_callbacks_run_in_order_before_exit_75_even_if_one_fails(control: Path, capsys) -> None:
    control.write_text(json.dumps({"action": "suspend"}), encoding="utf-8")
    calls = []

    @tq.on_suspend
    def broken() -> None:
        raise RuntimeError("disk full")

    tq.on_suspend(lambda: calls.append("saved"))
    with pytest.raises(SystemExit) as exc:
        tq.maybe_suspend()
    assert exc.value.code == tq.EXIT_SUSPENDED and calls == ["saved"]
    assert "on_suspend callback 'broken' failed: disk full" in capsys.readouterr().err


def test_suspend_request_reports_the_mode_and_deadline(control: Path) -> None:
    assert tq.suspend_request() is None
    control.write_text(json.dumps({"action": "suspend"}), encoding="utf-8")
    assert tq.suspend_request() == {"mode": "suspend", "deadline": None}
    control.write_text(json.dumps({"action": "suspend", "mode": "at_checkpoint", "deadline": 123.5}), encoding="utf-8")
    assert tq.suspend_request() == {"mode": "at_checkpoint", "deadline": 123.5}
    control.write_text(json.dumps({"action": "hold", "until": 9}), encoding="utf-8")
    assert tq.suspend_request() is None
