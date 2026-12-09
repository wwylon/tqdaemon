"""F-352: when the shared status snapshot expires, one thread recomputes it and the others reuse the result."""

from __future__ import annotations

import threading
import time

from tqdaemon.web import sse


class FakeHandler(sse.SSEMixin):
    _db_path = "x.db"
    calls = 0
    lock = threading.Lock()

    def _get_status(self):
        with FakeHandler.lock:
            FakeHandler.calls += 1
        time.sleep(0.2)  # a slow compute: everyone else arrives while it runs
        return {"n": FakeHandler.calls}


def test_expired_snapshot_is_computed_once_for_a_burst_of_clients(monkeypatch) -> None:
    # On a loaded host a thread could reach the cache after the short TTL had expired again and
    # recompute legitimately; a long TTL keeps the test about the burst, not the clock.
    monkeypatch.setattr(sse, "_STATUS_SNAP_TTL_SEC", 60.0)
    sse.clear_status_snapshot_cache()
    FakeHandler.calls = 0
    results: list = []
    barrier = threading.Barrier(8)

    def client() -> None:
        barrier.wait()
        results.append(FakeHandler()._shared_status())

    ts = [threading.Thread(target=client) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=30)
    assert FakeHandler.calls == 1 and len(results) == 8 and all(r == {"n": 1} for r in results)
