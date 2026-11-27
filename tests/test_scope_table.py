"""F-342: the write-token scope table is consistent by kind."""

from __future__ import annotations

import pytest

from tqdaemon.operator_features import scope_allows

OPERATOR_ACTIONS = [
    "/api/stop/p/t", "/api/retry/p/t", "/api/force/p/t", "/api/start-now/p/t", "/api/hold/p/t",
    "/api/unhold/p/t", "/api/priority/p/t", "/api/enable/p/t", "/api/project/freeze/p",
    "/api/project/unfreeze/p", "/api/project/pause/p", "/api/project/resume/p", "/api/tasks/bulk",
    "/api/tasks/retry-batch", "/api/runs/7/rerun", "/api/suites/s/retry", "/api/groups/g/stop",
]  # fmt: skip
SYSTEM_CHANGES = [
    "/api/config", "/api/tokens", "/api/project/relocate/p", "/api/project/rename/p", "/api/project/release/p",
    "/api/import", "/api/worker/register", "/api/tasks/p/t/yaml",
]  # fmt: skip


@pytest.mark.parametrize("path", OPERATOR_ACTIONS)
def test_write_token_may_operate_the_queue(path: str) -> None:
    assert scope_allows("write", "POST", path)
    assert not scope_allows("read", "POST", path)


@pytest.mark.parametrize("path", SYSTEM_CHANGES)
def test_write_token_cannot_change_the_system(path: str) -> None:
    assert not scope_allows("write", "POST", path)
    assert scope_allows("admin", "POST", path)


def test_validate_is_a_dry_run_every_scope_may_call() -> None:
    assert scope_allows("read", "POST", "/api/validate") and scope_allows("write", "POST", "/api/validate")
