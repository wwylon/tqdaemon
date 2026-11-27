"""F-300: the API token cannot be cleared while the daemon is bound to the network."""

from __future__ import annotations

import json

from tqdaemon.config import exposure_error
from tqdaemon.config_audit import build_config_detail


def test_clearing_token_on_lan_bind_refused() -> None:
    before = {"bind_host": "0.0.0.0", "auth_token": "secret"}  # noqa: S104
    assert exposure_error(before, {"auth_token": ""}) is not None
    assert exposure_error(before, {"auth_token": "other"}) is None


def test_binding_to_lan_needs_token() -> None:
    assert exposure_error({"bind_host": "127.0.0.1", "auth_token": ""}, {"bind_host": "0.0.0.0"}) is not None  # noqa: S104
    assert exposure_error({"bind_host": "127.0.0.1", "auth_token": ""}, {"bind_host": "127.0.0.1"}) is None
    # token and bind set together is fine
    assert (
        exposure_error({"bind_host": "127.0.0.1", "auth_token": ""}, {"bind_host": "0.0.0.0", "auth_token": "t"})
        is None
    )  # noqa: S104


def test_loopback_without_token_is_allowed() -> None:
    assert exposure_error({"bind_host": "127.0.0.1", "auth_token": "x"}, {"auth_token": ""}) is None


def test_audit_redacts_webhook_urls() -> None:
    raw = "https://hooks.example.com/services/T000/B000/SECRETPART?token=abc"
    d = json.dumps(build_config_detail({"notify_url": ""}, [("notify_url", raw)]))
    assert "SECRETPART" not in d and "abc" not in d
    assert "hooks.example.com" in d


def test_audit_shows_token_set_or_cleared_not_value() -> None:
    d = json.loads(build_config_detail({"auth_token": "supersecret"}, [("auth_token", "")]))
    assert d["changes"]["auth_token"] == {"old": "[set]", "new": "[empty]"}
    assert "supersecret" not in json.dumps(d)
