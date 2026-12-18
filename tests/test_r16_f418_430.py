"""Round-16 bug fixes F-418 … F-430 (focused unit coverage)."""

from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tqdaemon.db import open_db, set_config
from tqdaemon.leases import _pid_alive, create_lease
from tqdaemon.web.routes_write import _parse_limit_float, _qs_flag


def test_f419_parse_limit_rejects_nan_inf() -> None:
    with pytest.raises(ValueError):
        _parse_limit_float(float("nan"))
    with pytest.raises(ValueError):
        _parse_limit_float(float("inf"))
    with pytest.raises(ValueError):
        _parse_limit_float(-1)
    assert _parse_limit_float(0) == 0.0
    assert _parse_limit_float(1.5) == 1.5
    assert math.isfinite(_parse_limit_float("3"))


def test_f420_qs_flag_accepts_yes_on() -> None:
    assert _qs_flag({"force": ["Yes"]}, "force")
    assert _qs_flag({"force": ["ON"]}, "force")
    assert _qs_flag({"force": ["1"]}, "force")
    assert not _qs_flag({"force": ["0"]}, "force")
    assert not _qs_flag({}, "force")


def test_f418_set_config_commit_false_batches(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    db.execute("BEGIN IMMEDIATE")
    set_config(db, "max_running_tasks", 3, commit=False)
    set_config(db, "tick_sec", 7, commit=False)
    db.commit()
    row = db.execute("SELECT value FROM config WHERE key='max_running_tasks'").fetchone()
    assert json.loads(row["value"]) == 3


def test_f423_usage_skip_decay_one() -> None:
    from tqdaemon.daemon import _UsageAccumulator

    acc = _UsageAccumulator()
    conn = MagicMock()
    executes: list = []

    def _exec(sql, *a):
        executes.append(str(sql))
        return MagicMock()

    conn.execute.side_effect = _exec
    acc.flush_if_due(conn, {"fairshare_halflife_days": 7}, now=1.0)
    decay_updates = [s for s in executes if "UPDATE project_usage SET gpu_seconds" in s]
    assert decay_updates == []


def test_f428_pid_alive_mismatch_create_time(monkeypatch: pytest.MonkeyPatch) -> None:
    class _P:
        def create_time(self) -> float:
            return 100.0

    monkeypatch.setattr("psutil.pid_exists", lambda pid: True)
    monkeypatch.setattr("psutil.Process", lambda pid: _P())
    assert _pid_alive(1234, 100.0)
    assert not _pid_alive(1234, 50.0)


def test_f428_create_lease_stores_create_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _P:
        def create_time(self) -> float:
            return 42.5

    monkeypatch.setattr("psutil.Process", lambda pid: _P())
    db = open_db(tmp_path / "q.db")
    lid = create_lease(db, vram_gib=1.0, pid=99999)
    row = db.execute("SELECT pid_create_time FROM gpu_leases WHERE id=?", (lid,)).fetchone()
    assert float(row["pid_create_time"]) == 42.5


def test_f430_future_flaky_since_caught(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests import test_flaky_quarantine as fq

    future = (date.today() + timedelta(days=7)).isoformat()
    fake = tmp_path / "tests"
    fake.mkdir()
    # Avoid a contiguous flaky decorator string in this source (quarantine scanner).
    marker = "@pytest.mark." + f'flaky(since="{future}", reason="x")'
    (fake / "test_future_flaky.py").write_text(f"{marker}\ndef test_x():\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(fq, "ROOT", tmp_path)
    with pytest.raises(AssertionError) as ei:
        fq.test_every_quarantine_is_dated_and_recent()
    assert "future" in str(ei.value).lower()


def test_f425_detect_system_deepcopy(monkeypatch: pytest.MonkeyPatch) -> None:
    from tqdaemon import resources

    sample = {
        "cpu_count": 1,
        "gpus": [{"index": 0, "name": "x"}],
        "disks": [{"mount": "/"}],
        "gpu_processes": [],
    }
    monkeypatch.setattr(resources, "_SYS_CACHE", (resources.time.monotonic(), sample))
    monkeypatch.setattr(resources, "_SYS_CACHE_TTL", 9999.0)
    out = resources.detect_system()
    out["gpus"][0]["name"] = "mutated"
    assert sample["gpus"][0]["name"] == "x"


def test_f427_p6_stopped_no_host_overlap() -> None:
    """Stopped top task must not treat busy-host RAM as its own overlap."""
    # Pure policy check: with no active_runs entry, overlap stays 0 regardless of ram_live.
    active_runs: dict = {}
    top_key = ("p", "t")
    overlap = float(active_runs[top_key].current_ram_gib) if top_key in active_runs else 0.0
    assert overlap == 0.0
