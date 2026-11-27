"""F-302: scoped tokens cannot reach worker/sync/data routes."""

from __future__ import annotations

import pytest

from tqdaemon.operator_features import is_worker_path


@pytest.mark.parametrize(
    "path",
    [
        "/api/worker/next-task",
        "/api/yield-master",
        "/api/transfer/upload",
        "/api/bundle/p/abc",
        "/api/package/p/abc",
        "/api/sync/fingerprint/p",
        "/api/sync/manifest/p",
        "/api/sync/file/p/x.py",
        "/api/data/manifest/12",
        "/api/data/file/p/x.csv",
        "/api/data/push/3/out.bin",
    ],
)
def test_worker_only_paths(path: str) -> None:
    assert is_worker_path(path)


@pytest.mark.parametrize("path", ["/api/status", "/api/queue", "/api/tasks/p/t", "/api/data/blob/abc", "/api/messages"])
def test_ordinary_paths_not_worker(path: str) -> None:
    assert not is_worker_path(path)
