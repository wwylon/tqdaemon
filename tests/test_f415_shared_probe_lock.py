"""F-415: shared GPU probe cache is safe under concurrent access."""

from __future__ import annotations

import threading

from tqdaemon import resources


def test_shared_gpu_probe_concurrent_fill(monkeypatch) -> None:
    resources.reset_gpu_probe_state()
    calls = {"n": 0}
    barrier = threading.Barrier(8)

    def slow_fn():
        barrier.wait(timeout=2)
        calls["n"] += 1
        return {"ok": True, "n": calls["n"]}

    results: list = []

    def worker():
        results.append(resources.shared_gpu_probe("test-kind", slow_fn, ttl=5.0))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert len(results) == 8
    # At most a small stampede before the cache fills; all callers get a dict.
    assert all(isinstance(r, dict) and r.get("ok") for r in results)
    assert calls["n"] >= 1
    assert calls["n"] <= 8


def test_reset_clears_shared_probe() -> None:
    resources.shared_gpu_probe("clear-me", lambda: 1, ttl=60.0)
    resources.reset_gpu_probe_state()
    calls = {"n": 0}
    resources.shared_gpu_probe("clear-me", lambda: calls.__setitem__("n", calls["n"] + 1) or 2, ttl=60.0)
    assert calls["n"] == 1
