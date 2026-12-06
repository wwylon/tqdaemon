"""Webhook format ``telegram``: chat_id + bot token from an env var, never stored in the URL."""

from __future__ import annotations

from pathlib import Path

import pytest

from tqdaemon import messages, notify


def _validate(cfg: dict, tmp_path: Path, trusted: bool = True):
    return messages.validate_channel(
        "tg", cfg, trusted=trusted, home=tmp_path, project="p", root=tmp_path, allow_remote=False
    )


def test_channel_url_holds_env_ref_not_token(tmp_path: Path) -> None:
    clean, err = _validate(
        {"type": "webhook", "format": "telegram", "token_env": "TG_TOKEN", "chat_id": "42"}, tmp_path
    )
    assert err is None
    assert clean["url"] == "https://api.telegram.org/bot{env:TG_TOKEN}/sendMessage"
    payload = messages._webhook_payload(
        {"severity": "warn", "project": "p", "title": "t", "summary": ""}, "telegram", clean
    )
    assert payload["chat_id"] == "42" and payload["text"].startswith("[warn] p: t")


@pytest.mark.parametrize(
    "cfg", [{"chat_id": "42"}, {"token_env": "TG_TOKEN"}, {"token_env": "bad name", "chat_id": "1"}]
)
def test_missing_fields_rejected(tmp_path: Path, cfg: dict) -> None:
    clean, err = _validate({"type": "webhook", "format": "telegram", **cfg}, tmp_path)
    assert clean is None and "telegram" in err


def test_expand_env_url(monkeypatch) -> None:
    monkeypatch.setenv("TG_TOKEN", "123:abc")
    assert notify.expand_env_url("https://x/bot{env:TG_TOKEN}/m") == "https://x/bot123:abc/m"
    monkeypatch.delenv("TG_TOKEN")
    with pytest.raises(ValueError, match="TG_TOKEN"):
        notify.expand_env_url("https://x/bot{env:TG_TOKEN}/m")
