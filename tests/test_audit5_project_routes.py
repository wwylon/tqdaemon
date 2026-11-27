"""F-386: project POST routes resolve aliases and refuse unknown projects."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.master_worker import http_request, make_handler_env
from tqdaemon.config import Project


def test_freeze_unknown_project_is_404(tmp_path: Path) -> None:
    H, db, _ = make_handler_env(tmp_path, projects={"p": Project(name="p", root=tmp_path, queue_dir=tmp_path / "q")})
    assert http_request(H, "POST", "/api/project/freeze/nope")[0] == 404
    assert http_request(H, "POST", "/api/project/stop-all/nope")[0] == 404
    assert http_request(H, "POST", "/api/project/freeze/p")[0] == 200
    assert db.execute("SELECT COUNT(*) FROM config WHERE key LIKE '%nope%'").fetchone()[0] == 0


def test_freeze_old_name_resolves_alias(tmp_path: Path) -> None:
    H, db, _ = make_handler_env(
        tmp_path, projects={"new": Project(name="new", root=tmp_path, queue_dir=tmp_path / "q")}
    )
    db.execute("INSERT INTO project_aliases (old, new, created_at) VALUES ('old', 'new', '2026-01-01')")
    db.commit()
    code, body = http_request(H, "POST", "/api/project/freeze/old")
    assert code == 200, body
