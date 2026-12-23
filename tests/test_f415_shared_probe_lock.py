"""F-415: shared GPU probe cache is safe under concurrent access."""

from __future__ import annotations

import threading

from tqdaemon import resources


def test_shared_gpu_probe_concurrent_callers_share_one_probe() -> None:
    resources.reset_gpu_probe_state()
    calls = {"n": 0}
    entered, release = threading.Event(), threading.Event()

    def slow_fn():
        calls["n"] += 1
        entered.set()
        assert release.wait(30)
        return {"ok": True}

    results: list = []
    threads = [
        threading.Thread(target=lambda: results.append(resources.shared_gpu_probe("test-kind", slow_fn, ttl=60.0)))
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    assert entered.wait(30)
    release.set()
    for t in threads:
        t.join(timeout=30)
    assert results == [{"ok": True}] * 8 and calls["n"] == 1


def test_reset_clears_shared_probe() -> None:
    resources.shared_gpu_probe("clear-me", lambda: 1, ttl=60.0)
    resources.reset_gpu_probe_state()
    calls = {"n": 0}
    resources.shared_gpu_probe("clear-me", lambda: calls.__setitem__("n", calls["n"] + 1) or 2, ttl=60.0)
    assert calls["n"] == 1
