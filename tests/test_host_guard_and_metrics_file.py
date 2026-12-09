"""pause_on_battery / cpu_temp_max_c and the TQ_METRICS_PATH side file."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tqdaemon import filters
from tqdaemon.runner import ActiveRun


def test_battery_and_missing_sensors(monkeypatch) -> None:
    on_battery = SimpleNamespace(power_plugged=False, percent=50.0)
    monkeypatch.setattr(filters.psutil, "sensors_battery", lambda: on_battery, raising=False)
    monkeypatch.setattr(filters.psutil, "sensors_temperatures", dict, raising=False)
    assert "battery" in filters.host_block_reason(0, True)
    assert filters.host_block_reason(0, False) is None
    assert filters.host_block_reason(80, False) is None  # no sensor: never blocks
    monkeypatch.setattr(filters.psutil, "sensors_battery", lambda: None, raising=False)
    assert filters.host_block_reason(0, True) is None


def test_cpu_temperature(monkeypatch) -> None:
    hot = {"coretemp": [SimpleNamespace(current=91.0)]}
    monkeypatch.setattr(filters.psutil, "sensors_temperatures", lambda: hot, raising=False)
    assert "91" in filters.host_block_reason(90, False)
    assert filters.host_block_reason(95, False) is None


def test_metrics_file_is_read_once_and_only_whole_lines(tmp_path: Path) -> None:
    run = ActiveRun.__new__(ActiveRun)
    run._metrics_file = tmp_path / "m.jsonl"
    run._metrics_offset = 0
    run.progress_pct = None
    run.last_checkpoint_at = None
    run.last_metrics = {}
    run.metric_series = {}
    run._metrics_file.write_bytes(b'{"pct": 40, "loss": 0.5, "checkpoint": true, "log": 1}\nnot json\n{"loss": 0.4')
    run._drain_metrics_file()
    assert (run.progress_pct, run.last_metrics) == (40.0, {"loss": 0.5})
    assert run.last_checkpoint_at is not None
    with run._metrics_file.open("ab") as fh:
        fh.write(b"}\n")
    run._drain_metrics_file()
    assert run.last_metrics == {"loss": 0.4}
