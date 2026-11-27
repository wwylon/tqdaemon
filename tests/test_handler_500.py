"""F-338: a route that raises still answers (JSON 500) instead of dropping the connection."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.master_worker import http_request, make_handler_env


def test_unhandled_route_error_is_a_json_500(tmp_path: Path, monkeypatch) -> None:
    H, db, _ = make_handler_env(tmp_path)

    def boom(self):
        raise RuntimeError("route bug")

    monkeypatch.setattr(H, "_get_notifications", boom)
    code, body = http_request(H, "GET", "/api/notifications")
    assert code == 500
    assert body["error"].startswith("internal error (RuntimeError)")
    assert "route bug" not in body["error"]  # no exception text to the client
    db.close()


def test_bad_since_is_a_400_not_a_crash(tmp_path: Path) -> None:
    H, db, _ = make_handler_env(tmp_path)
    code, _body = http_request(H, "GET", "/api/runs/1/history?since=x")
    assert code == 400 and "integer" in _body["error"]
    db.close()
