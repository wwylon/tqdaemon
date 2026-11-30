"""C-007: single nvidia-smi query for memory + util."""

from __future__ import annotations

from tqdaemon.resources import GpuDeviceSample, probe_gpu_device_sample, probe_gpu_memory_used


def test_probe_gpu_device_sample_parses_csv(monkeypatch) -> None:
    class Proc:
        returncode = 0
        stdout = "2048, 55\n1024, 10\n"
        stderr = ""

    monkeypatch.setattr("tqdaemon.resources.resolve_nvidia_smi", lambda: "nvidia-smi")
    monkeypatch.setattr("tqdaemon.resources.subprocess.run", lambda *a, **k: Proc())
    sample = probe_gpu_device_sample(timeout=1.0)
    assert isinstance(sample, GpuDeviceSample)
    assert sample.memory_used_gib == 3.0  # (2048+1024)/1024
    assert sample.util_pct == 55.0
    assert probe_gpu_memory_used(timeout=1.0) == 3.0


def test_probe_gpu_device_sample_missing_binary(monkeypatch) -> None:
    monkeypatch.setattr("tqdaemon.resources.resolve_nvidia_smi", lambda: None)
    sample = probe_gpu_device_sample()
    assert sample.memory_used_gib is None
    assert sample.util_pct is None
