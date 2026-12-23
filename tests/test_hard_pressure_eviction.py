"""Hard RAM/VRAM eviction: caps, dying runs, VRAM path, no-victim case."""

import pytest

from tests.test_daemon_tick_helpers import PressureRun
from tqdaemon import daemon, pressure, resources


def _patch(monkeypatch, *, host_used=98.0):
    monkeypatch.setattr(pressure, "ram_used_gib", lambda **_k: host_used)
    errs = []
    monkeypatch.setattr(pressure, "set_task_error", lambda *a, **k: errs.append((a[1:3], a[3])))

    def pick(conn, items, needed_gib, resource):
        # biggest consumer of the relevant resource first
        attr = "current_vram_gib" if resource == "vram" else "current_ram_gib"
        items = sorted(items, key=lambda kv: -getattr(kv[1], attr))
        return items[0][0], [(k, 1.0) for k, _ in items]

    monkeypatch.setattr(pressure, "pick_victim", pick)
    return errs


def test_ram_stop_cap_limits_victims_per_tick(monkeypatch):
    errs = _patch(monkeypatch)
    runs = {("p", f"t{i}"): PressureRun(ram=20.0) for i in range(4)}
    cfg = {"ram_hard_limit_pct": 95, "ram_limit_pct": 50, "stop_max_per_tick": 2}
    daemon._enforce_hard_pressure(object(), cfg, {"ram_total_gib": 100.0}, runs, 0.0)
    assert sum(r.stopped for r in runs.values()) == 2
    assert len(errs) == 2


def test_ram_stops_only_until_under_soft_limit(monkeypatch):
    _patch(monkeypatch, host_used=98.0)
    big, small = PressureRun(ram=30.0), PressureRun(ram=1.0)
    runs = {("p", "big"): big, ("p", "small"): small}
    cfg = {"ram_hard_limit_pct": 95, "ram_limit_pct": 80, "stop_max_per_tick": 5}
    daemon._enforce_hard_pressure(object(), cfg, {"ram_total_gib": 100.0}, runs, 0.0)
    assert big.stopped and not small.stopped  # 98-30=68 < 80 soft limit


def test_dying_run_counts_as_relief_and_is_not_restopped(monkeypatch):
    errs = _patch(monkeypatch, host_used=98.0)
    dying = PressureRun(ram=30.0)
    dying.stop_reason = "ram_hard"
    live = PressureRun(ram=5.0)
    runs = {("p", "dying"): dying, ("p", "live"): live}
    cfg = {"ram_hard_limit_pct": 95, "ram_limit_pct": 80, "stop_max_per_tick": 5}
    out = daemon._enforce_hard_pressure(object(), cfg, {"ram_total_gib": 100.0}, runs, 0.0)
    assert not dying.stopped and not live.stopped and errs == []
    assert out is None


def test_no_victim_returns_none(monkeypatch):
    _patch(monkeypatch)
    monkeypatch.setattr(pressure, "pick_victim", lambda *a, **k: (None, []))
    run = PressureRun(ram=30.0)
    cfg = {"ram_hard_limit_pct": 95, "ram_limit_pct": 80}
    out = daemon._enforce_hard_pressure(object(), cfg, {"ram_total_gib": 100.0}, {("p", "t"): run}, 0.0)
    assert out is None and not run.stopped


def test_vram_pressure_stops_biggest_and_uses_vram_error(monkeypatch):
    errs = _patch(monkeypatch, host_used=1.0)  # RAM fine
    big, small = PressureRun(vram=20.0), PressureRun(vram=2.0)
    runs = {("p", "big"): big, ("p", "small"): small}
    cfg = {"vram_hard_limit_pct": 90, "gpu_limit_pct": 80, "recovery_cooldown_sec": 10}
    info = {"ram_total_gib": 100.0, "gpu_vram_total_gib": 24.0}
    out = daemon._enforce_hard_pressure(object(), cfg, info, runs, 100.0)
    assert big.stopped and big.stop_reason == "vram_hard" and not small.stopped
    assert errs[0][0] == ("p", "big")
    assert errs[0][1] == daemon.tqerr.STOP_VRAM
    assert out == 110.0


def test_vram_below_hard_limit_is_left_alone(monkeypatch):
    errs = _patch(monkeypatch, host_used=1.0)
    run = PressureRun(vram=10.0)
    cfg = {"vram_hard_limit_pct": 90}
    info = {"ram_total_gib": 100.0, "gpu_vram_total_gib": 24.0}
    out = daemon._enforce_hard_pressure(object(), cfg, info, {("p", "t"): run}, 0.0)
    assert out is None and not run.stopped and errs == []


def test_pressure_block_reason_text_is_stable(monkeypatch, capsys):
    """Wave 4.3 (PressureSpec): operator-facing wording of RAM / VRAM stops is unchanged."""
    monkeypatch.setattr(pressure, "ram_used_gib", lambda **_k: 98.0)
    seen = []
    monkeypatch.setattr(
        pressure, "set_task_error", lambda conn, p, t, code, block_reason=None: seen.append((code, block_reason))
    )
    monkeypatch.setattr(
        pressure, "pick_victim", lambda conn, items, needed_gib, resource: (items[0][0], [(items[0][0], 1.5)])
    )
    cfg = {"ram_hard_limit_pct": 95, "ram_limit_pct": 80, "vram_hard_limit_pct": 90, "gpu_limit_pct": 50}
    info = {"ram_total_gib": 100.0, "gpu_vram_total_gib": 10.0, "gpus": [{"vram_used_gib": 9.5}]}
    daemon._enforce_hard_pressure(object(), cfg, info, {("p", "r"): PressureRun(ram=30.0)}, 0.0)
    daemon._enforce_hard_pressure(
        object(), {**cfg, "ram_hard_limit_pct": 99}, info, {("p", "g"): PressureRun(vram=9.5)}, 0.0
    )
    assert seen == [
        ("tq.stop.ram", "RAM: host 98.0 > hard 95.0 (soft 80.0, total 100.0); victim RSS 30.00 GiB"),
        ("tq.stop.vram", "VRAM: device 9.5 > hard 9.0 (soft 5.0, total 10.0); victim VRAM 9.50 GiB"),
    ]
    out = capsys.readouterr().out
    assert "RAM hard limit: stopping p/r (host 98.0 > hard 95.0; task RSS 30.00 GiB; score=1.50)" in out
    assert "VRAM hard limit: stopping p/g (VRAM 9.5 > hard 9.0; task VRAM 9.50 GiB; score=1.50)" in out


@pytest.fixture
def _no_note():
    yield
    resources.set_outside_ram_note("")
    pressure._no_relief_logged[0] = None


CFG = {"ram_hard_limit_pct": 95, "ram_limit_pct": 80, "stop_max_per_tick": 5}


def test_no_task_is_stopped_when_an_outside_program_holds_the_memory(monkeypatch, capsys, _no_note):
    errs = _patch(monkeypatch, host_used=98.0)
    runs = {("p", "a"): PressureRun(ram=0.2), ("p", "b"): PressureRun(ram=1.0)}
    runs["p", "b"]._psutil_procs = {7: None}
    monkeypatch.setattr(
        pressure,
        "last_ram_holders",
        lambda n: [
            {"pid": 7, "name": "python.exe", "rss_gib": 1.0, "private_gib": 1.0},
            {"pid": 9, "name": "git.exe", "rss_gib": 2.0, "private_gib": 17.0},
        ],
    )
    for _ in range(2):  # the second tick does not log again
        assert daemon._enforce_hard_pressure(object(), CFG, {"ram_total_gib": 100.0}, runs, 0.0) is None
    assert errs == [] and not any(r.stopped for r in runs.values())
    out = capsys.readouterr().out
    assert out.count("git.exe (pid 9) 17.0 GiB") == 1 and "python.exe" not in out
    assert "git.exe" in resources._outside_suffix()
    monkeypatch.setattr(pressure, "ram_used_gib", lambda **_k: 50.0)
    daemon._enforce_hard_pressure(object(), CFG, {"ram_total_gib": 100.0}, runs, 0.0)
    assert resources._outside_suffix() == ""


def test_stops_only_to_the_hard_limit_when_soft_is_out_of_reach(monkeypatch):
    _patch(monkeypatch, host_used=98.0)
    big, small = PressureRun(ram=4.0), PressureRun(ram=2.0)
    runs = {("p", "big"): big, ("p", "small"): small}
    daemon._enforce_hard_pressure(object(), CFG, {"ram_total_gib": 100.0}, runs, 0.0)
    assert big.stopped and not small.stopped  # 98-4=94 < hard 95; soft 80 cannot be reached


def test_tiny_run_is_spared_when_the_others_suffice(monkeypatch):
    _patch(monkeypatch, host_used=98.0)
    # Cheapest to kill is the tiny one: it must not even be a candidate.
    monkeypatch.setattr(
        pressure,
        "pick_victim",
        lambda conn, items, needed_gib, resource: (
            min(items, key=lambda kv: kv[1].current_ram_gib)[0],
            [(k, 1.0) for k, _ in items],
        ),
    )
    big, tiny = PressureRun(ram=30.0), PressureRun(ram=0.2)
    runs = {("p", "big"): big, ("p", "tiny"): tiny}
    daemon._enforce_hard_pressure(object(), CFG, {"ram_total_gib": 100.0}, runs, 0.0)
    assert big.stopped and not tiny.stopped


def test_many_small_runs_are_still_stopped_when_all_are_needed(monkeypatch):
    _patch(monkeypatch, host_used=98.0)
    runs = {("p", f"t{i}"): PressureRun(ram=1.0) for i in range(20)}
    daemon._enforce_hard_pressure(object(), {**CFG, "stop_max_per_tick": 99}, {"ram_total_gib": 100.0}, runs, 0.0)
    assert sum(r.stopped for r in runs.values()) == 18  # 98-18=80
