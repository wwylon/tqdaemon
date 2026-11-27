"""API token lifetime: optional expiry (enforced on every request) and rotation (new secret, old revoked)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from tests.test_token_project_scope import _call, env  # noqa: F401 - the fixture and the auth-enforcing caller
from tqdaemon.operator_features import create_token, list_tokens, rotate_token


def test_creation_with_and_without_expiry(env) -> None:  # noqa: F811
    _, db = env
    never = create_token(db, "forever", "read")
    assert never["expires_at"] is None
    week = create_token(db, "week", "read", None, 7)
    span = datetime.fromisoformat(week["expires_at"]) - datetime.fromisoformat(week["created_at"])
    assert timedelta(days=6, hours=23) < span < timedelta(days=7, hours=1)
    for bad in ("x", 0, -3, 4000, 1.5):
        with pytest.raises(ValueError, match="expires_in_days"):
            create_token(db, "bad", "read", None, bad)
    assert [t["expires_at"] is None for t in list_tokens(db)] == [True, False]


def test_an_expired_token_is_refused_but_a_live_one_works(env) -> None:  # noqa: F811
    handler, db = env
    live = create_token(db, "live", "read", None, 30)["token"]
    old = create_token(db, "old", "read", None, 30)
    db.execute(
        "UPDATE api_tokens SET expires_at = ? WHERE id = ?",
        ((datetime.now(UTC) - timedelta(minutes=1)).isoformat(), old["id"]),
    )
    db.commit()
    assert _call(handler, "GET", "/api/queue", live)[0] == 200
    assert _call(handler, "GET", "/api/queue", old["token"])[0] == 401


def test_rotation_keeps_scope_projects_and_lifetime_and_revokes_the_old(env) -> None:  # noqa: F811
    handler, db = env
    first = create_token(db, "ci", "write", ["proj"], 10)
    fresh = rotate_token(db, first["id"])
    assert fresh and fresh["id"] != first["id"] and fresh["token"] != first["token"]
    assert (fresh["name"], fresh["scope"], fresh["projects"]) == ("ci", "write", ["proj"])
    span = datetime.fromisoformat(fresh["expires_at"]) - datetime.fromisoformat(fresh["created_at"])
    assert timedelta(days=9, hours=23) < span < timedelta(days=10, hours=1)
    assert _call(handler, "GET", "/api/queue?project=proj", first["token"])[0] == 401  # old secret is dead
    assert _call(handler, "GET", "/api/queue?project=proj", fresh["token"])[0] == 200
    assert rotate_token(db, first["id"]) is None  # already revoked
    assert rotate_token(db, 99999) is None


def test_rotate_route_is_admin_only_and_audited(env) -> None:  # noqa: F811
    handler, db = env
    target = create_token(db, "ci", "read")
    reader = create_token(db, "r", "write")["token"]
    code, _ = _call(handler, "POST", f"/api/tokens/{target['id']}/rotate", reader)
    assert code == 403  # a write token cannot manage tokens
    code, body = _call(handler, "POST", f"/api/tokens/{target['id']}/rotate", "legacy-secret-token")
    assert code == 200
    data = json.loads(body) if isinstance(body, (bytes, str)) else body
    assert data["ok"] and data["token"].startswith("tq_live_") and data["id"] != target["id"]
    row = db.execute("SELECT detail FROM operator_audit WHERE action='token_rotate'").fetchone()
    assert row and "new id=" in row[0]
    assert _call(handler, "POST", "/api/tokens/99999/rotate", "legacy-secret-token")[0] == 404


def test_feed_scope_reads_only_the_atom_feed(env) -> None:  # noqa: F811
    from tqdaemon.operator_features import project_scope_allows, scope_allows

    handler, db = env
    feed = create_token(db, "reader", "feed", ["demo"], 30)
    assert scope_allows("feed", "GET", "/api/messages.atom")
    for method, path in (
        ("GET", "/api/messages"), ("GET", "/api/queue"), ("GET", "/api/status"), ("POST", "/api/messages/ack-all"),
        ("POST", "/api/stop/p/t"), ("GET", "/api/tokens"),
    ):  # fmt: skip
        assert not scope_allows("feed", method, path), (method, path)
    # through the real auth path: the feed is readable for its own project only, nothing else is
    assert _call(handler, "GET", "/api/messages.atom?project=demo", feed["token"])[0] == 200
    assert _call(handler, "GET", "/api/messages.atom?project=other", feed["token"])[0] == 403
    assert _call(handler, "GET", "/api/queue?project=demo", feed["token"])[0] == 403
    assert project_scope_allows(["demo"], "GET", "/api/messages.atom", {"project": ["demo"]})


def test_feed_token_in_the_url_does_not_trigger_the_deprecation_warning(env, monkeypatch) -> None:  # noqa: F811
    from tqdaemon.web import handler as h

    handler, db = env
    feed = create_token(db, "reader", "feed")["token"]
    seen: list[int] = []
    monkeypatch.setattr(h, "_warn_query_token_once", lambda: seen.append(1))
    code, _ = _call(handler, "GET", f"/api/messages.atom?tq_token={feed}", None)
    assert code == 200 and seen == []  # the header-less URL form is what this scope is for
    read = create_token(db, "r", "read")["token"]
    _call(handler, "GET", f"/api/queue?tq_token={read}", None)
    assert seen == [1]  # any other query token still warns
