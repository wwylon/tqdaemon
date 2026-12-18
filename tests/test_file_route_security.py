"""C-043 residual: traversal / auth / path escape on file-ish GET routes."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.master_worker import http_request, make_handler_env
from tqdaemon.config import Project


def _proj(tmp_path: Path, *, sync_push: tuple[str, ...] = ()) -> dict[str, Project]:
    root = tmp_path / "proj"
    data = root / "data"
    data.mkdir(parents=True)
    (data / "ok.txt").write_text("secret-ok", encoding="utf-8")
    (root / "outside.txt").write_text("nope", encoding="utf-8")
    q = root / "experiments" / "operator_queue"
    q.mkdir(parents=True)
    return {"p": Project(name="p", root=root, queue_dir=q, sync_push=sync_push)}


def test_data_file_rejects_traversal(tmp_path: Path) -> None:
    H, db, _ = make_handler_env(tmp_path / "home", projects=_proj(tmp_path))
    code, _ = http_request(H, "GET", "/api/data/file/p/data/../outside.txt")
    assert code == 403
    code_ok, body = http_request(H, "GET", "/api/data/file/p/data/ok.txt")
    assert code_ok == 200 and body == b"secret-ok"
    db.close()


def test_data_file_rejects_encoded_traversal(tmp_path: Path) -> None:
    H, db, _ = make_handler_env(tmp_path / "home", projects=_proj(tmp_path))
    code, _ = http_request(H, "GET", "/api/data/file/p/data/%2e%2e/outside.txt")
    assert code in (403, 404)
    db.close()


def test_data_file_rejects_symlink_escape(tmp_path: Path) -> None:
    projects = _proj(tmp_path)
    root = projects["p"].root
    target = tmp_path / "escape.txt"
    target.write_text("escaped", encoding="utf-8")
    link = root / "data" / "link.txt"
    try:
        link.symlink_to(target)
    except OSError:
        # Windows without symlink privilege — skip
        return
    H, db, _ = make_handler_env(tmp_path / "home", projects=projects)
    code, _ = http_request(H, "GET", "/api/data/file/p/data/link.txt")
    assert code == 403
    db.close()


def test_sync_file_rejects_path_outside_allowlist(tmp_path: Path) -> None:
    projects = _proj(tmp_path, sync_push=("src/**",))
    root = projects["p"].root
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("print(1)\n", encoding="utf-8")
    H, db, _ = make_handler_env(tmp_path / "home", projects=projects)
    code_ok, body = http_request(H, "GET", "/api/sync/file/p/src/a.py")
    assert code_ok == 200 and b"print" in body
    code, data = http_request(H, "GET", "/api/sync/file/p/../outside.txt")
    assert code == 403
    err = data.get("error", "") if isinstance(data, dict) else str(data)
    assert "allowlist" in err.lower() or "missing" in err.lower() or code == 403
    code2, _ = http_request(H, "GET", "/api/sync/file/p/outside.txt")
    assert code2 == 403
    db.close()


def test_package_rejects_path_like_hash(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TQDAEMON_HOME", str(tmp_path))
    H, db, _ = make_handler_env(tmp_path)
    for bad in ("../x", "a/b", "..", "not hex!"):
        code, _ = http_request(H, "GET", f"/api/package/p/{bad}")
        assert code in (400, 404)
    db.close()
