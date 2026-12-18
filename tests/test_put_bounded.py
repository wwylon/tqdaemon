"""C-040 residual: put_bounded enforces BOUNDS maxsize."""

from __future__ import annotations

from tqdaemon._caches import put_bounded


def test_put_bounded_evicts_oldest_tenth() -> None:
    cache: dict[int, str] = {}
    for i in range(10):
        put_bounded(cache, i, f"v{i}", maxsize=10)
    assert len(cache) == 10
    put_bounded(cache, 10, "new", maxsize=10)
    assert 10 in cache and cache[10] == "new"
    assert len(cache) == 10  # dropped 1 (= max(1, 10//10))
    assert 0 not in cache


def test_put_bounded_update_same_key_does_not_evict() -> None:
    cache = {i: i for i in range(5)}
    put_bounded(cache, 2, 99, maxsize=5)
    assert cache[2] == 99 and len(cache) == 5


def test_put_bounded_none_maxsize_unbounded() -> None:
    cache: dict[int, int] = {}
    for i in range(20):
        put_bounded(cache, i, i, maxsize=None)
    assert len(cache) == 20
