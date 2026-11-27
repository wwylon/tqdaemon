"""F-323: a failed pre-probe is "unreachable", never "offline" (no SQLite fallback next to a live master)."""

from __future__ import annotations

from pathlib import Path

import tqdaemon._cli_helpers as helpers
import tqdaemon.master_client as mc


def test_failed_probe_with_live_daemon_is_unreachable_not_offline(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("TQ_MASTER", raising=False)
    monkeypatch.setattr(helpers, "_daemon_running", lambda home: 1234)  # pid alive
    monkeypatch.setattr(mc, "api_request", lambda *a, **k: None)  # busy: nothing answers
    out = mc.via_master(tmp_path, "POST", "/api/cli/sync", body={}, timeout=mc.CLI_SYNC_TIMEOUT_SEC)
    assert out is not None and out["unreachable"] is True and out["ok"] is False


def test_failed_probe_with_explicit_master_is_unreachable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TQ_MASTER", "http://10.0.0.5:8765")
    monkeypatch.setattr(mc, "api_request", lambda *a, **k: None)
    out = mc.via_master(tmp_path, "POST", "/api/x", body={}, timeout=30.0)
    assert out is not None and out["unreachable"] is True and "TQ_MASTER" in out["error"]


def test_no_daemon_is_still_offline(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("TQ_MASTER", raising=False)
    monkeypatch.setattr(helpers, "_daemon_running", lambda home: None)
    assert mc.via_master(tmp_path, "POST", "/api/x", body={}, timeout=30.0) is None
