"""Webhook format ``ntfy``: topic URL in the config, JSON publishing to the server root."""

from __future__ import annotations

from pathlib import Path

import pytest

from tqdaemon import messages


def _validate(url: str, tmp_path: Path):
    cfg = {"type": "webhook", "format": "ntfy", "url": url}
    return messages.validate_channel(
        "n", cfg, trusted=True, home=tmp_path, project="p", root=tmp_path, allow_remote=False
    )


def test_topic_moves_from_the_url_into_the_payload(tmp_path: Path) -> None:
    clean, err = _validate("https://ntfy.sh/my-topic", tmp_path)
    assert err is None and clean["url"] == "https://ntfy.sh/" and clean["topic"] == "my-topic"
    msg = {"severity": "action", "project": "p", "title": "t", "summary": "s"}
    payload = messages._webhook_payload(msg, "ntfy", clean)
    assert payload == {"topic": "my-topic", "message": "[action] p: t — s", "priority": 5}


@pytest.mark.parametrize("url", ["https://ntfy.sh", "https://ntfy.sh/"])
def test_a_url_without_a_topic_is_rejected(tmp_path: Path, url: str) -> None:
    clean, err = _validate(url, tmp_path)
    assert clean is None and "topic" in err
