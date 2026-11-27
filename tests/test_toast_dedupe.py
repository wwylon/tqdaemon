"""F-335: `toast_notifications` and a subscribed `toast` channel must not toast the same finished run twice."""

from __future__ import annotations

import sys
import types

from tqdaemon import notify


def _fake_winotify(monkeypatch):
    shown: list[str] = []

    class Notification:
        def __init__(self, **kw):
            self.title = kw["title"]

        def set_audio(self, *a, **k):
            pass

        def show(self):
            shown.append(self.title)

    mod = types.SimpleNamespace(Notification=Notification, audio=types.SimpleNamespace(Default=object()))
    monkeypatch.setitem(sys.modules, "winotify", mod)
    return shown


def test_same_key_toasts_once_different_keys_toast_each(monkeypatch) -> None:
    shown = _fake_winotify(monkeypatch)
    key = notify.task_toast_key("p", "t", 7)
    notify._send_toast("tq: t failed", "p", dedupe_key=key)
    notify._send_toast("tq: t failed (message)", "p", dedupe_key=key)  # the other path, same run
    notify._send_toast("tq: t failed", "p", dedupe_key=notify.task_toast_key("p", "t", 8))  # a new run
    notify._send_toast("no key", "p")
    notify._send_toast("no key", "p")  # keyless toasts are never deduped (system alerts, etc.)
    assert shown == ["tq: t failed", "tq: t failed", "no key", "no key"]


def test_entries_expire(monkeypatch) -> None:
    shown = _fake_winotify(monkeypatch)
    notify._send_toast("a", "m", dedupe_key="k")
    notify._toast_recent_cache["k"] -= notify._TOAST_DEDUPE_SEC + 1  # the first one is old now
    notify._send_toast("a", "m", dedupe_key="k")
    assert shown == ["a", "a"]


def test_message_toast_channel_shares_the_key_with_the_legacy_toast(monkeypatch) -> None:
    from pathlib import Path

    from tqdaemon import messages

    shown = _fake_winotify(monkeypatch)
    notify._send_toast("tq: t failed", "p", dedupe_key=notify.task_toast_key("p", "t", 5))  # legacy path first
    msg = {"project": "p", "task_id": "t", "run_id": 5, "kind": "task.failed", "severity": "warn",
           "title": "t failed", "summary": "exit 1", "id": 1}  # fmt: skip
    eff = messages.Effective(project="p", root=None)
    eff.channels = {"desk": {"type": "toast"}}
    assert messages._push(Path("."), eff, "desk", msg, False) == "shown"  # reports shown, but no second toast
    assert shown == ["tq: t failed"]
