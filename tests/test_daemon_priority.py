"""The daemon runs above its tasks (daemon_cpu_priority) and a "normal" task does not inherit that."""

from __future__ import annotations

from tqdaemon import platform_proc


def test_normal_task_priority_is_explicit_on_windows(monkeypatch) -> None:
    monkeypatch.setattr(platform_proc.sys, "platform", "win32")
    assert platform_proc.priority_creationflags("normal") == 0x20
    assert platform_proc.priority_creationflags("below_normal") == 0x4000


def test_only_above_normal_on_windows_changes_anything(monkeypatch) -> None:
    calls: list[int] = []

    class P:
        def nice(self, v: int) -> None:
            calls.append(v)

    import psutil

    monkeypatch.setattr(psutil, "Process", P)
    monkeypatch.setattr(platform_proc.sys, "platform", "linux")
    assert not platform_proc.raise_daemon_priority("above_normal")
    monkeypatch.setattr(platform_proc.sys, "platform", "win32")
    assert not platform_proc.raise_daemon_priority("normal")
    assert platform_proc.raise_daemon_priority("above_normal") and calls == [0x8000]


def test_config_accepts_the_two_levels() -> None:
    from tqdaemon.config import validate_config

    assert validate_config("daemon_cpu_priority", "normal") is None
    assert validate_config("daemon_cpu_priority", "realtime")
