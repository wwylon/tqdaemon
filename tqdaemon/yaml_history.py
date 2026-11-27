"""Previous versions of task YAML files saved from the UI / API (round-4 open item: YAML history and undo).

Every ``PUT /api/tasks/<p>/<t>/yaml`` keeps the text it replaced under
``<home>/yaml_history/<project>/<task_id>/<UTC stamp>-<sha12>.yaml`` (newest ``KEEP`` per task). Restoring a version
is an ordinary save of its text, so it goes through the same validation, ownership gate and audit row.
No schema change: the files are the history.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any

KEEP = 10
_SAFE = re.compile(r"[^A-Za-z0-9_.-]")
_NAME = re.compile(r"^(\d{8}T\d{6}\d{6}Z)-([0-9a-f]{12})\.yaml$")


def _dir(home: Path, project: str, task_id: str) -> Path:
    return Path(home) / "yaml_history" / _SAFE.sub("_", project) / _SAFE.sub("_", task_id)


def save_previous(home: Path, project: str, task_id: str, text: str) -> str | None:
    """Keep ``text`` (the version being replaced). Returns the version id, or None when there was nothing to keep."""
    if not text:
        return None
    d = _dir(home, project, task_id)
    d.mkdir(parents=True, exist_ok=True)
    now = time.time()
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now)) + f"{int((now % 1) * 1_000_000):06d}Z"
    version = f"{stamp}-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"
    (d / f"{version}.yaml").write_text(text, encoding="utf-8", newline="")
    for old in sorted(d.glob("*.yaml"))[:-KEEP]:
        old.unlink(missing_ok=True)
    return version


def list_versions(home: Path, project: str, task_id: str) -> list[dict[str, Any]]:
    """Newest first: ``[{version, saved_at, bytes}]``."""
    d = _dir(home, project, task_id)
    out: list[dict[str, Any]] = []
    for p in sorted(d.glob("*.yaml"), reverse=True) if d.is_dir() else []:
        m = _NAME.match(p.name)
        if not m:
            continue
        s = m.group(1)
        saved = f"{s[0:4]}-{s[4:6]}-{s[6:8]}T{s[9:11]}:{s[11:13]}:{s[13:15]}Z"
        out.append({"version": p.stem, "saved_at": saved, "bytes": p.stat().st_size})
    return out


def read_version(home: Path, project: str, task_id: str, version: str) -> str | None:
    """Text of one kept version; None for an unknown or malformed id (never a path outside the history folder)."""
    if not _NAME.match(f"{version}.yaml"):
        return None
    p = _dir(home, project, task_id) / f"{version}.yaml"
    return p.read_text(encoding="utf-8") if p.is_file() else None
