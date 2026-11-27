"""Wave B reliability: F-268 HTTP watchdog, F-270 settle clamp, F-271 GPU headroom."""

from __future__ import annotations

from tqdaemon.resources import ResourceBudget, gpu_admit_held_gib, gpu_headroom_gib
from tqdaemon.tick_watchdog import TickWatchdog


def test_f268_http_probe_dumps_after_two_failures() -> None:
    dumps: list[int] = []

    def fail(_url: str, _timeout: float) -> None:
        raise TimeoutError("down")

    wd = TickWatchdog(
        status_url="http://127.0.0.1:9/api/status",
        http_fail_limit=2,
        http_get=fail,
        http_dump=lambda n: dumps.append(n),
    )
    assert wd.check_http() is False
    assert dumps == []
    assert wd.check_http() is True
    assert dumps == [2]
    assert wd.check_http() is False  # one-shot dump
    assert dumps == [2]


def test_f268_http_probe_resets_on_success() -> None:
    state = {"n": 0}

    def flaky(_url: str, _timeout: float) -> None:
        state["n"] += 1
        if state["n"] == 1:
            raise TimeoutError("once")

    dumps: list[int] = []
    wd = TickWatchdog(
        status_url="http://127.0.0.1:9/api/status",
        http_fail_limit=2,
        http_get=flaky,
        http_dump=lambda n: dumps.append(n),
    )
    assert wd.check_http() is False
    assert wd.check_http() is False  # success resets
    assert dumps == []


def test_f271_gpu_headroom_matches_c3_max_live_declared() -> None:
    system = {
        "cpu_total_cores": 8,
        "ram_total_gib": 64.0,
        "gpu_vram_total_gib": 6.0,
        "gpus": [{"index": 0, "vram_gib": 6.0}],
    }
    cfg = {"cpu_limit_pct": 100, "gpu_limit_pct": 100, "ram_limit_pct": 80, "ram_hard_limit_pct": 95}
    b = ResourceBudget(system, cfg)
    b.gpu_live = 1.0
    held = gpu_admit_held_gib(b, declared_tasks_vram=5.0, leased_vram=0.0)
    assert held == 5.0  # max(1, 5)
    assert gpu_headroom_gib(b, declared_tasks_vram=5.0, leased_vram=0.0) == 1.0
    b.gpu_live = 5.5
    assert gpu_admit_held_gib(b, declared_tasks_vram=5.0, leased_vram=0.0) == 5.5
