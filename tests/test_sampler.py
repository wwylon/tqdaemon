"""Sampling off the tick: tqdaemon.sampler.RunSampler, ActiveRun.sample and the background working-set walk."""

from __future__ import annotations

import time

import pytest

from tqdaemon import resources, tick_profile
from tqdaemon.runner import ActiveRun
from tqdaemon.sampler import RunSampler


class _Run:
    def __init__(self) -> None:
        self.calls: list[tuple[object, bool]] = []

    def sample(self, cmap, *, heartbeat: bool) -> None:
        self.calls.append((cmap, heartbeat))


@pytest.fixture(autouse=True)
def _walks(monkeypatch):
    walks: list[int] = []
    monkeypatch.setattr(resources, "refresh_working_sets", lambda: walks.append(1))
    tick_profile.reset()
    yield walks
    tick_profile.reset()


def test_each_pass_samples_every_run_and_heartbeats_on_their_own_cadence(_walks) -> None:
    now = [1000.0]
    a, b = _Run(), _Run()
    s = RunSampler(
        {"a": a, "b": b},
        interval=lambda: 5.0,
        heartbeat=lambda: 30.0,
        children_map=lambda: {1: [2]},
        clock=lambda: now[0],
    )
    assert not s.fresh(60)
    s.run_once()
    now[0] += 5
    s.run_once()
    now[0] += 30
    s.run_once()
    assert [h for _c, h in a.calls] == [True, False, True] and b.calls == a.calls
    assert a.calls[0][0] == {1: [2]}
    assert _walks == [1, 1, 1] and s.fresh(1)
    assert tick_profile.snapshot()["tick_phases"]["sampler_pass"]["n"] == 3


def test_one_failing_run_does_not_stop_the_others() -> None:
    class Bad:
        def sample(self, cmap, *, heartbeat: bool) -> None:
            raise RuntimeError("psutil blew up")

    good = _Run()
    RunSampler({"x": Bad(), "y": good}, interval=lambda: 5.0, heartbeat=lambda: 30.0, children_map=dict).run_once()
    assert len(good.calls) == 1


def test_no_children_map_when_nothing_runs() -> None:
    def boom():
        raise AssertionError("no process table walk without runs")

    RunSampler({}, interval=lambda: 5.0, heartbeat=lambda: 30.0, children_map=boom).run_once()


def test_thread_marks_and_unmarks_the_background_walker() -> None:
    s = RunSampler({}, interval=lambda: 0.5, heartbeat=lambda: 30.0, children_map=dict)
    s.start()
    deadline = time.monotonic() + 10
    while not resources._background_walker[0] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert resources._background_walker[0]
    s.stop()
    s.join(10)
    assert not resources._background_walker[0]


def test_with_a_background_walker_callers_reuse_a_late_walk(monkeypatch) -> None:
    walks: list[int] = []

    def scan(*, budget_sec: float):
        walks.append(1)
        return True, 0.5, []

    monkeypatch.setattr(resources, "_scan_working_sets", scan)
    monkeypatch.setattr(resources, "_ws_cache", [(time.monotonic() - 20, True, 9.0, 0.5, [])])  # past the 5 s TTL
    monkeypatch.setattr(resources, "_background_walker", [True])
    assert resources.ram_used_gib() <= 0.5 and walks == []
    monkeypatch.setattr(resources, "_ws_cache", [(time.monotonic() - 120, True, 9.0, 0.5, [])])  # sampler stuck
    resources.ram_used_gib()
    assert walks == [1]


def test_active_run_sample_does_gpu_and_active_cpu_only_on_heartbeats(monkeypatch) -> None:
    run = ActiveRun.__new__(ActiveRun)
    seen: list[str] = []
    monkeypatch.setattr(ActiveRun, "_sample_tree", lambda self, cmap=None: seen.append("tree") or {1})
    monkeypatch.setattr(ActiveRun, "_note_history_sample", lambda self: seen.append("history"))
    monkeypatch.setattr(ActiveRun, "_update_gpu", lambda self, live: seen.append("gpu"))
    monkeypatch.setattr(ActiveRun, "refresh_active_cpu", lambda self: seen.append("active"))
    run.sample({}, heartbeat=False)
    assert seen == ["tree", "history"]
    seen.clear()
    run.sample({}, heartbeat=True)
    assert seen == ["tree", "history", "gpu", "active"]
