"""Power limit, power draw and throttled time of the GPU per run (nnlab request 2026-12-26)."""

from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace as NS

import pytest

from tqdaemon import daemon, gpu_power, resources
from tqdaemon.gpu_power import CardReading, RunPower, run_fields


def card(cap: float, *, limit=20.0, util=99.0, index=0, power=19.0) -> CardReading:
    return CardReading(index, util, power, limit, 35.0, 1200.0, {"sw_power_cap": cap, "sw_thermal": 5.0})


def test_throttled_time_is_the_counter_difference_between_start_and_end() -> None:
    p = RunPower()
    p.note([card(1000.0, util=0)], using=False, now=0)
    p.note([card(1012.5)], using=True, now=30)
    p.note([card(1040.25)], using=False, now=60)
    f = run_fields(p.dumps())
    assert f["throttled_sec"] == {"sw_power_cap": 40.2, "sw_thermal": 0.0}
    assert (f["avg_power_w"], f["power_limit_w"], f["power_default_w"]) == (19.0, 20.0, 35.0)
    assert p.sample() == (19.0, 20.0, 1200.0)


def test_a_restarted_daemon_continues_from_the_saved_reading() -> None:
    p = RunPower()
    p.note([card(100.0)], using=True, now=0)
    q = RunPower(p.dumps())
    q.note([card(130.0)], using=True, now=60)  # the run went on while the daemon was away
    assert run_fields(q.dumps())["throttled_sec"]["sw_power_cap"] == 30.0


def test_reset_or_impossible_counters_are_not_counted() -> None:
    p = RunPower()
    p.note([card(100.0)], using=True, now=0)
    p.note([card(2.0)], using=True, now=30)  # driver reloaded
    p.note([card(900.0)], using=True, now=60)  # more than the 30 s that passed
    p.note([card(910.0)], using=True, now=90)
    assert run_fields(p.dumps())["throttled_sec"]["sw_power_cap"] == 10.0


def test_the_busiest_card_describes_the_run() -> None:
    p = RunPower()
    for t in (0, 30):
        p.note([card(t, index=0, util=1, limit=35), card(t / 2, index=1, util=90, limit=30)], using=True, now=t)
    f = run_fields(p.dumps())
    assert f["power_limit_w"] == 30.0 and f["throttled_sec"]["sw_power_cap"] == 15.0


def test_nothing_measured_stays_empty() -> None:
    assert set(run_fields(None).values()) == {None}
    assert set(run_fields("not json").values()) == {None}
    assert RunPower().dumps() is None and RunPower().sample() == (None, None, None)
    assert gpu_power.describe(run_fields(None)) == ""


def test_lowered_limit_needs_most_samples() -> None:
    p = RunPower()
    for t, limit in enumerate((35, 35, 20, 20)):
        p.note([card(0, limit=limit)], using=True, now=t)
    assert p.lowered_limit() is None  # half is not most
    p.note([card(0)], using=True, now=9)
    assert p.lowered_limit() == (20.0, 35.0)
    near = RunPower()
    for t in range(5):
        near.note([card(0, limit=33.0)], using=True, now=t)  # within 10 % of the default
    assert near.lowered_limit() is None


def _nvml(monkeypatch, returned: int = 0) -> None:
    mod = types.ModuleType("pynvml")
    mod.NVML_CLOCK_GRAPHICS = 0
    for i, const in enumerate(gpu_power.REASONS.values()):
        setattr(mod, const, 70 + i)
    mod.nvmlInit = lambda: None
    mod.nvmlDeviceGetCount = lambda: 1
    mod.nvmlDeviceGetHandleByIndex = lambda i: i
    mod.nvmlDeviceGetUtilizationRates = lambda h: NS(gpu=97)
    mod.nvmlDeviceGetPowerUsage = lambda h: 18199
    mod.nvmlDeviceGetEnforcedPowerLimit = lambda h: 20000
    mod.nvmlDeviceGetClockInfo = lambda h, kind: 1500
    mod.nvmlDeviceGetFieldValues = lambda h, ids: [
        NS(fieldId=i, nvmlReturn=returned if i == 71 else 0, value=NS(ullVal=2_052_533_710_560)) for i in ids
    ]
    monkeypatch.delenv("TQ_NO_NVML", raising=False)
    monkeypatch.setattr(resources, "_nvml_state", {"mod": None, "failed_at": None})
    monkeypatch.setitem(sys.modules, "pynvml", mod)


def test_reading_converts_units_and_skips_what_the_card_lacks(monkeypatch) -> None:
    _nvml(monkeypatch, returned=3)  # NVML_ERROR_NOT_SUPPORTED for sw_thermal
    (c,) = gpu_power.read_cards()
    assert c.counters["sw_power_cap"] == pytest.approx(2052.53371056) and "sw_thermal" not in c.counters
    assert (c.power_w, c.limit_w, c.default_w, c.clock_mhz) == (18.2, 20.0, None, 1500.0)


def test_no_nvml_reads_nothing(monkeypatch) -> None:
    monkeypatch.setenv("TQ_NO_NVML", "1")
    assert gpu_power.read_cards() == []


@pytest.mark.parametrize("util,limit,warned", [(95.0, 20.0, True), (30.0, 20.0, False), (95.0, 35.0, False)])
def test_busy_gpu_with_a_lowered_limit_is_reported_once(monkeypatch, util, limit, warned) -> None:
    sent = []
    monkeypatch.setattr(daemon, "_gpu_message", lambda *a, **k: sent.append((a[4], k["dedupe"])))
    power = RunPower()
    for t in range(4):
        power.note([card(0, limit=limit)], using=True, now=t)
    run = NS(gpu_power=power, gpu_util_ema=util)
    for _ in range(2):
        daemon._warn_lowered_power_limit(None, None, ("p", "t"), run)
    assert sent == ([("run.gpu_throttled", "20")] if warned else [])


def test_a_project_hears_of_a_limit_once(tmp_path) -> None:
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "queue.db")
    for run_id, limit in ((1, "20"), (2, "20"), (3, "25")):
        daemon._gpu_message(
            db, tmp_path, ("p", "t"), NS(run_id=run_id), "run.gpu_throttled", "x", "s", "b", dedupe=limit
        )
    assert [r[0] for r in db.execute("SELECT count FROM messages ORDER BY id")] == [2, 1]


def test_run_detail_result_and_metrics_show_the_fields(tmp_path) -> None:
    from tqdaemon.db import open_db, record_resource_sample
    from tqdaemon.metrics_snapshot import build_run_metrics
    from tqdaemon.operator_features import run_detail

    p = RunPower()
    p.note([card(0)], using=True, now=0)
    p.note([card(12)], using=True, now=20)
    db = open_db(tmp_path / "queue.db")
    db.execute(
        "INSERT INTO runs(project, task_id, status, started_at, gpu_power_json) VALUES('p','t','completed',?,?)",
        ("2026-12-26T00:00:00+00:00", p.dumps()),
    )
    record_resource_sample(db, 1, 1.0, 1.0, 1.0, 99.0, *p.sample())
    d = run_detail(db, 1)
    assert d["throttled_sec"]["sw_power_cap"] == 12.0 and "gpu_power_json" not in d
    m = build_run_metrics(db, "p", "t", home=tmp_path, include_history=True)
    assert m["gpu_power"]["power_limit_w"] == 20.0 and m["history"][0]["power_w"] == 19.0
    assert gpu_power.describe(m["gpu_power"]) == "avg 19 W, limit 20 W (default 35 W), slowed down: sw_power_cap 12s"


def test_schema_50_database_gets_the_columns(tmp_path) -> None:
    from tqdaemon.db import open_db

    path = tmp_path / "queue.db"
    db = open_db(path)
    db.execute("ALTER TABLE runs DROP COLUMN gpu_power_json")
    for c in gpu_power.SAMPLE_FIELDS:
        db.execute(f"ALTER TABLE resource_history DROP COLUMN {c}")
    db.execute("UPDATE config SET value = ? WHERE key = 'schema_version'", (json.dumps(50),))
    db.commit()
    db.close()
    db = open_db(path)
    assert "gpu_power_json" in {r["name"] for r in db.execute("PRAGMA table_info(runs)")}
    assert set(gpu_power.SAMPLE_FIELDS) <= {r["name"] for r in db.execute("PRAGMA table_info(resource_history)")}


def test_the_run_taken_over_after_a_restart_keeps_its_starting_reading(tmp_path, monkeypatch) -> None:
    from tqdaemon import adopt, lifecycle
    from tqdaemon.db import open_db

    db = open_db(tmp_path / "queue.db")
    db.execute(
        "INSERT INTO runs(project, task_id, status, started_at, pid, log_path, gpu_power_json) "
        "VALUES('p','t','running','2026-12-26T00:00:00+00:00',1,'x.log','saved')"
    )
    seen = []
    monkeypatch.setattr(adopt, "live_wrapper", lambda *a: True)
    monkeypatch.setattr(lifecycle, "get_task", lambda *a: {"task_id": "t"})
    monkeypatch.setattr(lifecycle.ActiveRun, "adopt", lambda conn, task, row, **k: seen.append(row["gpu_power_json"]))
    lifecycle.adopt_live_runs(db, tmp_path, {})
    assert seen == ["saved"]
