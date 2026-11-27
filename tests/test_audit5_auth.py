"""Audit round 5: auth hardening (Wave B)."""

from __future__ import annotations

from pathlib import Path

from tqdaemon.db import open_db, set_config
from tqdaemon.web.responses import _get_auth_config


def test_f378_cleared_token_seen_immediately(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    set_config(db, "auth_token", "x" * 32)
    db.commit()
    assert _get_auth_config(db, tmp_path / "q.db")["auth_token"] == "x" * 32
    set_config(db, "auth_token", "y" * 32)
    db.commit()
    assert _get_auth_config(db, tmp_path / "q.db")["auth_token"] == "y" * 32


def test_f379_rotate_refuses_expired_and_double_rotate(tmp_path: Path) -> None:
    from tqdaemon.operator_features import create_token, rotate_token

    db = open_db(tmp_path / "q.db")
    t = create_token(db, "a", "read")
    fresh = rotate_token(db, t["id"])
    assert fresh is not None
    assert rotate_token(db, t["id"]) is None  # already revoked: no second live token
    live = db.execute("SELECT COUNT(*) FROM api_tokens WHERE revoked_at IS NULL").fetchone()[0]
    assert live == 1
    e = create_token(db, "b", "read", expires_in_days=1)
    db.execute("UPDATE api_tokens SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (e["id"],))
    db.commit()
    assert rotate_token(db, e["id"]) is None
    assert not db.in_transaction


def test_f379_create_token_scope_none_is_a_value_error(tmp_path: Path) -> None:
    import pytest

    from tqdaemon.operator_features import create_token

    db = open_db(tmp_path / "q.db")
    with pytest.raises(ValueError):
        create_token(db, "a", None)  # type: ignore[arg-type]


def test_f380_redact_config_hides_all_webhook_urls() -> None:
    from tqdaemon.web.responses import _redact_config

    out = _redact_config(
        {"auth_token": "s3cret", "notify_url": "https://h/x?k=1", "ollama_unload_url": "http://u:p@host:1/hook?key=2"}
    )
    assert out["auth_token"] == "***"
    assert "key=2" not in out["ollama_unload_url"] and "u:p" not in out["ollama_unload_url"]
    assert "k=1" not in out["notify_url"]


def test_f385_local_token_not_sent_to_remote_master(tmp_path: Path, monkeypatch) -> None:
    from tqdaemon import master_client

    db = open_db(tmp_path / "queue.db")
    set_config(db, "auth_token", "L" * 32)
    db.commit()
    db.close()
    monkeypatch.delenv("TQ_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("TQ_MASTER", "http://10.0.0.5:8765")
    assert not any("L" * 32 in v for v in master_client._auth_headers(tmp_path).values())
    monkeypatch.setenv("TQ_MASTER", "http://127.0.0.1:8765")
    assert any("L" * 32 in v for v in master_client._auth_headers(tmp_path).values())
    monkeypatch.setenv("TQ_MASTER", "http://10.0.0.5:8765")
    monkeypatch.setenv("TQ_AUTH_TOKEN", "E" * 32)
    assert any("E" * 32 in v for v in master_client._auth_headers(tmp_path).values())


def test_f388_project_roots_admin_only_and_docs_csp(tmp_path: Path) -> None:
    from tqdaemon.operator_features import scope_allows

    assert not scope_allows("read", "GET", "/api/project-roots")
    assert scope_allows("admin", "GET", "/api/project-roots")
    from tqdaemon.web import routes_read

    assert "script-src 'none'" in routes_read._DOCS_CSP


def test_f337_float_and_int_query_params_are_clamped() -> None:
    from tqdaemon.web.routes_read import _qs_float, _qs_int

    assert _qs_float({"older_than_days": ["nan"]}, "older_than_days", 30.0, 0.0, 3650.0) == 30.0
    assert _qs_float({"older_than_days": ["inf"]}, "older_than_days", 30.0, 0.0, 3650.0) == 30.0
    assert _qs_float({"older_than_days": ["-5"]}, "older_than_days", 30.0, 0.0, 3650.0) == 0.0
    assert _qs_int({"hours": ["99999999"]}, "hours", 24, 1, 24 * 366) == 24 * 366
    assert _qs_int({"offset": ["-3"]}, "offset", 0, 0, 10) == 0
