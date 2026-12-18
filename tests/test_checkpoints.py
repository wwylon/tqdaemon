"""C-045: checkpoint browser list + restore."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.master_worker import http_request, make_handler_env
from tqdaemon.checkpoints import list_checkpoints, restore_checkpoint


def test_list_and_restore_checkpoints(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    ckpt = root / "runs" / "train" / "checkpoint.json"
    ckpt.parent.mkdir(parents=True)
    ckpt.write_text('{"step": 10}\n', encoding="utf-8")
    (root / "runs" / "train" / "checkpoint.bak.json").write_text('{"step": 5}\n', encoding="utf-8")
    items = list_checkpoints(root)
    paths = {i["path"] for i in items}
    assert "runs/train/checkpoint.json" in paths
    assert "runs/train/checkpoint.bak.json" in paths
    assert items[0]["keys"] == ["step"]

    dest = "runs/train/checkpoint.json"
    src = "runs/train/checkpoint.bak.json"
    out = restore_checkpoint(root, source_rel=src, dest_rel=dest)
    assert out["ok"] is True
    assert '"step": 5' in ckpt.read_text(encoding="utf-8")


def test_restore_rejects_escape(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "checkpoint.json").write_text("{}", encoding="utf-8")
    bad = restore_checkpoint(root, source_rel="../outside.json", dest_rel="checkpoint.json")
    assert bad["ok"] is False


def test_http_checkpoints_list(tmp_path: Path) -> None:
    from tqdaemon.config import DEFAULT_QUEUE_DIR, Project

    home = tmp_path / "home"
    root = tmp_path / "proj"
    q = root / DEFAULT_QUEUE_DIR
    q.mkdir(parents=True)
    ckpt = root / "runs" / "checkpoint.json"
    ckpt.parent.mkdir(parents=True)
    ckpt.write_text('{"ok": true}', encoding="utf-8")
    proj = Project(name="demo", root=root, queue_dir=q)
    H, _db, _ = make_handler_env(home, projects={"demo": proj})
    code, body = http_request(H, "GET", "/api/checkpoints?project=demo")
    assert code == 200
    assert body["ok"] is True
    assert any(c["path"] == "runs/checkpoint.json" for c in body["checkpoints"])
