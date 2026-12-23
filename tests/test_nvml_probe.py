"""NVML path of the per-pass GPU probes: in-process queries, nvidia-smi only as the fallback."""

from __future__ import annotations

import sys
import types

import pytest

from tqdaemon import resources


class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _fake_nvml(*, procs=None, fail_init=False, fail_query=False):
    mod = types.ModuleType("pynvml")

    def init():
        if fail_init:
            raise RuntimeError("no driver")

    def count():
        if fail_query:
            raise RuntimeError("device lost")
        return 2

    mod.nvmlInit = init
    mod.nvmlDeviceGetCount = count
    mod.nvmlDeviceGetHandleByIndex = lambda i: i
    mod.nvmlDeviceGetMemoryInfo = lambda h: _Obj(used=(1 + h) * 1024**3, total=6 * 1024**3)
    mod.NVML_TEMPERATURE_GPU = 0
    mod.nvmlSystemGetDriverVersion = lambda: b"577.1"
    mod.nvmlDeviceGetName = lambda h: f"GPU {h}"
    mod.nvmlDeviceGetTemperature = lambda h, _kind: 50
    mod.nvmlDeviceGetPowerUsage = lambda h: 35500
    mod.nvmlDeviceGetUtilizationRates = lambda h: _Obj(gpu=40 + h)
    mod.nvmlDeviceGetComputeRunningProcesses = lambda h: (procs or {}).get(h, [])
    return mod


@pytest.fixture
def nvml(monkeypatch):
    monkeypatch.delenv("TQ_NO_NVML", raising=False)
    monkeypatch.setattr(resources, "_nvml_state", {"mod": None, "failed_at": None})
    monkeypatch.setattr(resources, "_gpu_proc_meta", lambda pid: {"name": f"p{pid}.exe", "cmdline_short": ""})

    def install(**kw):
        monkeypatch.setitem(sys.modules, "pynvml", _fake_nvml(**kw))

    return install


def _no_smi(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("nvidia-smi must not run when NVML works")

    monkeypatch.setattr(resources.subprocess, "run", boom)


def test_device_sample_uses_nvml_without_spawning(nvml, monkeypatch):
    nvml()
    _no_smi(monkeypatch)
    sample = resources.probe_gpu_device_sample()
    assert sample.memory_used_gib == 3.0  # 1 GiB + 2 GiB
    assert sample.util_pct == 41.0  # F-424: max across devices (40 + 41)


def test_inventory_uses_nvml_without_spawning(nvml, monkeypatch):
    nvml()
    _no_smi(monkeypatch)
    probe = resources.probe_gpus()
    assert probe.ok and len(probe.gpus) == 2
    assert probe.gpus[1] == {
        "index": 1,
        "name": "GPU 1",
        "vram_gib": 6.0,
        "vram_used_gib": 2.0,
        "driver_version": "577.1",
        "temperature_c": 50.0,
        "utilization_pct": 41.0,
        "power_draw_w": 35.5,
        "power_limit_w": None,  # not supported by this board: the other fields still arrive
    }


def test_driver_reserved_memory_is_not_counted_as_used(nvml, monkeypatch):
    nvml()
    mod = sys.modules["pynvml"]
    mod.nvmlMemory_v2 = 2
    mod.nvmlDeviceGetMemoryInfo = lambda h, version=1: _Obj(
        used=0 if version == 2 else 1024**3, total=6 * 1024**3, reserved=1024**3
    )
    _no_smi(monkeypatch)
    assert resources.probe_gpus().gpus[0]["vram_used_gib"] == 0.0
    assert resources.probe_gpu_device_sample().memory_used_gib == 0.0


def test_inventory_falls_back_when_nvml_breaks(nvml, monkeypatch):
    nvml(fail_query=True)
    monkeypatch.setattr(resources, "resolve_nvidia_smi", lambda: None)
    assert not resources.probe_gpus().ok


def test_compute_apps_sums_vram_per_pid_across_devices(nvml, monkeypatch):
    nvml(
        procs={
            0: [_Obj(pid=10, usedGpuMemory=1024**3), _Obj(pid=11, usedGpuMemory=None)],
            1: [_Obj(pid=10, usedGpuMemory=1024**3)],
        }
    )
    _no_smi(monkeypatch)
    probe = resources.probe_gpu_compute_apps()
    assert probe.ok
    by_pid = {r["pid"]: r for r in probe.processes}
    assert by_pid[10]["vram_gib"] == 2.0 and not by_pid[10]["vram_unknown"]
    assert by_pid[11]["vram_unknown"] and by_pid[11]["name"] == "p11.exe"


def test_init_failure_falls_back_and_is_not_retried_at_once(nvml, monkeypatch):
    nvml(fail_init=True)
    monkeypatch.setattr(resources, "resolve_nvidia_smi", lambda: None)
    assert resources.probe_gpu_device_sample().memory_used_gib is None
    assert resources._nvml_state["failed_at"] is not None
    nvml()  # a working module now, but the retry window has not passed
    assert resources._nvml() is None


def test_query_failure_drops_nvml(nvml, monkeypatch):
    nvml(fail_query=True)
    monkeypatch.setattr(resources, "resolve_nvidia_smi", lambda: None)
    assert not resources.probe_gpu_compute_apps().ok
    assert resources._nvml_state["mod"] is None


def test_env_switch_disables_nvml(nvml, monkeypatch):
    nvml()
    monkeypatch.setenv("TQ_NO_NVML", "1")
    assert resources._nvml() is None
