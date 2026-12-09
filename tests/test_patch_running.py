"""tq patch on a running task: the YAML is saved, the row follows after the run; that is not a failure."""

from __future__ import annotations

from tqdaemon._cli_task import _report_patch


def test_running_task_patch_is_not_reported_as_failed(capsys) -> None:
    assert _report_patch("p/t", {"enabled": False}, {"enabled": 1}, {"enabled": 1}, running=True) == 0
    assert "enabled: 1 -> 0 (in the YAML; applies when the current run ends)" in capsys.readouterr().out


def test_idle_task_patch_that_did_not_take_still_fails(capsys) -> None:
    assert _report_patch("p/t", {"enabled": False}, {"enabled": 1}, {"enabled": 1}) == 1
