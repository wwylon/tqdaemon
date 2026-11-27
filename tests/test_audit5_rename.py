"""F-398: rename moves messaging.yaml subscriptions."""

from __future__ import annotations

from pathlib import Path

from tqdaemon.messages import operator_config_path, rename_project_subscriptions


def test_subscriptions_follow_rename(tmp_path: Path) -> None:
    path = operator_config_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# header\nprojects:\n  old:\n    subscribe:\n    - channel: ui\n      mask: ['*']\n", encoding="utf-8"
    )
    assert rename_project_subscriptions(tmp_path, "old", "new")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# header") and "new:" in text and "old:" not in text
    assert not rename_project_subscriptions(tmp_path, "old", "new")  # nothing left to move
