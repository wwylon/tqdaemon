"""List checkpoint files under a project for the task drawer (C-045).

Checkpoints are task-owned files (via ``tq_client.save_checkpoint``); this module
only discovers and optionally restores them — it does not invent a second store.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_MAX_FILES = 50
_MAX_DEPTH = 4
_NAME_HINTS = ("checkpoint", "ckpt", "state")


def _is_checkpoint_name(name: str) -> bool:
    low = name.lower()
    if not (low.endswith(".json") or low.endswith(".pt") or low.endswith(".ckpt") or low.endswith(".bin")):
        return False
    return any(h in low for h in _NAME_HINTS)


def list_checkpoints(root: Path, *, limit: int = _MAX_FILES) -> list[dict[str, Any]]:
    """Walk ``root`` (bounded) for checkpoint-like files; newest first."""
    root = root.resolve()
    if not root.is_dir():
        return []
    found: list[tuple[float, Path]] = []
    root_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        p = Path(dirpath)
        if len(p.parts) - root_depth > _MAX_DEPTH:
            dirnames.clear()
            continue
        # Skip venvs / caches
        dirnames[:] = [
            d
            for d in dirnames
            if d not in {".git", ".venv", "venv", "node_modules", "__pycache__", ".tox", ".mypy_cache"}
        ]
        for name in filenames:
            if not _is_checkpoint_name(name):
                continue
            fp = p / name
            try:
                st = fp.stat()
            except OSError:
                continue
            found.append((st.st_mtime, fp))
    found.sort(key=lambda x: x[0], reverse=True)
    out: list[dict[str, Any]] = []
    for mtime, fp in found[: max(1, min(int(limit), _MAX_FILES))]:
        entry: dict[str, Any] = {
            "path": str(fp.relative_to(root)).replace("\\", "/"),
            "abs_path": str(fp),
            "size": fp.stat().st_size,
            "mtime": datetime.fromtimestamp(mtime, tz=UTC).isoformat(),
        }
        if fp.suffix.lower() == ".json":
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    entry["keys"] = sorted(data.keys())[:20]
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                pass
        out.append(entry)
    return out


def _under_root(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


def restore_checkpoint(root: Path, *, source_rel: str, dest_rel: str) -> dict[str, Any]:
    """Copy ``source_rel`` over ``dest_rel`` under ``root`` (both must stay inside root)."""
    root = root.resolve()
    src = (root / source_rel).resolve()
    dst = (root / dest_rel).resolve()
    if not _under_root(root, src):
        return {"ok": False, "error": "source escapes project root"}
    if not _under_root(root, dst):
        return {"ok": False, "error": "dest escapes project root"}
    if not src.is_file():
        return {"ok": False, "error": "source not found"}
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return {"ok": True, "path": str(dst.relative_to(root)).replace("\\", "/")}
