"""Wave 6: one rename-rotation helper for the start-time daemon.log and the append-only logs."""

from __future__ import annotations

from pathlib import Path

from tqdaemon.logio import rotate_by_rename


def test_rotates_only_past_the_limit(tmp_path: Path) -> None:
    p = tmp_path / "x.log"
    p.write_bytes(b"a" * 10)
    assert rotate_by_rename(p, 10) is False and p.exists()
    p.write_bytes(b"b" * 11)
    assert rotate_by_rename(p, 10) is True
    assert not p.exists() and (tmp_path / "x.log.1").read_bytes() == b"b" * 11


def test_replaces_an_older_rotation_and_supports_dry_run(tmp_path: Path) -> None:
    p = tmp_path / "x.log"
    (tmp_path / "x.log.1").write_bytes(b"old")
    p.write_bytes(b"c" * 20)
    assert rotate_by_rename(p, 10, dry_run=True) is True and p.exists()  # would rotate, did not
    assert rotate_by_rename(p, 10) is True
    assert (tmp_path / "x.log.1").read_bytes() == b"c" * 20


def test_missing_file_is_not_an_error(tmp_path: Path) -> None:
    assert rotate_by_rename(tmp_path / "nope.log", 1) is False


def test_prune_rotate_logs_uses_it(tmp_path: Path) -> None:
    from tqdaemon._cli_prune import rotate_logs

    (tmp_path / "notify.jsonl").write_bytes(b"z" * 50)
    (tmp_path / "prune_log.jsonl").write_bytes(b"z" * 5)
    assert rotate_logs(tmp_path, max_bytes=10, dry_run=False) == ["notify.jsonl"]
    assert (tmp_path / "notify.jsonl.1").exists() and (tmp_path / "prune_log.jsonl").exists()
