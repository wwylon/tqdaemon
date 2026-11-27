"""F-395: lease grants are guarded and oversize leases do not block the line."""

from __future__ import annotations

from pathlib import Path

from tqdaemon.db import open_db
from tqdaemon.leases import create_lease, get_lease, grant_waiting


def test_oversize_lease_expired_not_blocking(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    big = create_lease(db, vram_gib=100)
    small = create_lease(db, vram_gib=2)
    granted = grant_waiting(db, 10, total_vram_gib=24)
    assert granted == [small]
    assert get_lease(db, big)["status"] == "expired"


def test_released_lease_not_revived(tmp_path: Path) -> None:
    db = open_db(tmp_path / "q.db")
    lid = create_lease(db, vram_gib=2)
    db.execute("UPDATE gpu_leases SET status='released' WHERE id=?", (lid,))
    db.commit()
    assert grant_waiting(db, 10) == []
    assert get_lease(db, lid)["status"] == "released"
