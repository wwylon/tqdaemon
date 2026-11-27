"""F-305: only admin tokens may list or manage API tokens."""

from __future__ import annotations

from tqdaemon.operator_features import scope_allows


def test_token_list_admin_only() -> None:
    assert scope_allows("admin", "GET", "/api/tokens") is True
    assert scope_allows("read", "GET", "/api/tokens") is False
    assert scope_allows("write", "GET", "/api/tokens") is False
    assert scope_allows("write", "POST", "/api/tokens") is False


def test_ordinary_reads_still_allowed() -> None:
    assert scope_allows("read", "GET", "/api/queue") is True
    assert scope_allows("write", "GET", "/api/status") is True


def test_project_scoped_tokens_read_only_their_own_messages() -> None:
    from tqdaemon.operator_features import project_scope_allows

    mine = ["demo"]
    assert project_scope_allows(mine, "GET", "/api/messages", {"project": ["demo"]})
    assert project_scope_allows(mine, "GET", "/api/messages.atom", {"project": ["demo"]})
    assert not project_scope_allows(mine, "GET", "/api/messages", {})  # an unscoped list is refused
    assert not project_scope_allows(mine, "GET", "/api/messages", {"project": ["other"]})
    assert not project_scope_allows(mine, "GET", "/api/messages", {"project": ["demo", "other"]})
    assert not project_scope_allows(mine, "GET", "/api/messages/config", {"project": ["demo"]})  # operator channels
    assert not project_scope_allows(mine, "POST", "/api/messages/ack-all", {"project": ["demo"]})


def test_f376_scoped_token_cannot_widen_with_projects_or_set() -> None:
    from tqdaemon.operator_features import _PROJECT_SCOPED_GET, project_scope_allows

    path = "/api/queue" if "/api/queue" in _PROJECT_SCOPED_GET else next(iter(_PROJECT_SCOPED_GET))
    mine = ["demo"]
    assert project_scope_allows(mine, "GET", path, {"project": ["demo"]})
    assert not project_scope_allows(mine, "GET", path, {"project": ["demo"], "projects": ["demo,other"]})
    assert not project_scope_allows(mine, "GET", path, {"project": ["demo"], "set": ["all"]})
    assert project_scope_allows(mine, "GET", path, {"project": ["demo"], "projects": ["demo"]})
