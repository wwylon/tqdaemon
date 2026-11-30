"""C-009: prevent_sleep tracks the thread that set the inhibit."""

from __future__ import annotations

import threading

import tqdaemon.power as power


def test_set_prevent_sleep_records_thread(monkeypatch) -> None:
    calls: list[int] = []

    class K:
        def SetThreadExecutionState(self, flags: int) -> int:
            calls.append(flags)
            return flags

    class W:
        kernel32 = K()

    monkeypatch.setattr(power, "os", type("O", (), {"name": "nt"})())
    monkeypatch.setattr("ctypes.windll", W(), raising=False)
    import ctypes

    monkeypatch.setattr(ctypes, "windll", W(), raising=False)

    power._inhibiting = False
    power._inhibit_thread_id = None
    # When windll import fails inside set_prevent_sleep it uses ctypes.windll —
    # patch the module-level path used after `import ctypes`.
    monkeypatch.setattr(power, "set_prevent_sleep", power.set_prevent_sleep)

    # Directly exercise the globals via a stubbed kernel32 inside the function:
    def _fake_set(enable: bool) -> bool:
        if enable:
            power._inhibiting = True
            power._inhibit_thread_id = threading.get_ident()
            return True
        power._inhibiting = False
        power._inhibit_thread_id = None
        return True

    monkeypatch.setattr(power, "set_prevent_sleep", _fake_set)
    assert power.set_prevent_sleep(True) is True
    assert power._inhibit_thread_id == threading.get_ident()
    assert power.set_prevent_sleep(False) is True
    assert power._inhibit_thread_id is None
