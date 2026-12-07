"""``tq init``: register the current folder as a project (no hand-editing of projects.yaml).

Appends one entry to ``projects.yaml`` (created if missing, comments and line endings of an existing file kept)
and creates the project's queue folder. Refuses a name or a root that is already registered.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from tqdaemon.config import DEFAULT_QUEUE_DIR, load_projects, registry_path

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class InitError(Exception):
    """User-facing reason a project could not be registered."""


def default_name(root: Path) -> str:
    """Folder name made safe as a project id (``my project`` -> ``my-project``)."""
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", root.name).strip("-._")
    return name or "project"


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(a.resolve()) == os.path.normcase(b.resolve())
    except OSError:
        return a == b


def register(home: Path, root: Path, name: str | None = None) -> tuple[str, Path]:
    """Register ``root`` under ``name`` (default: folder name). Returns ``(name, queue_dir)``."""
    root = root.resolve()
    if not root.is_dir():
        raise InitError(f"{root} is not a folder")
    name = name or default_name(root)
    if not NAME_RE.match(name):
        raise InitError(f"project name {name!r} must match [A-Za-z0-9][A-Za-z0-9_.-]*")
    existing = load_projects(home)
    if name in existing:
        raise InitError(f"project {name!r} is already registered (root {existing[name].root}); pick another name")
    for other, p in existing.items():
        if _same(p.root, root):
            raise InitError(f"{root} is already registered as {other!r}")
    path = registry_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_bytes().decode("utf-8") if path.exists() else ""
    nl = "\r\n" if "\r\n" in text else "\n"
    if not re.search(r"(?m)^projects:\s*(#.*)?$", text):
        text = text + ("" if not text or text.endswith(("\n", "\r\n")) else nl) + "projects:" + nl
    elif not text.endswith(("\n", "\r\n")):
        text += nl
    root_yaml = str(root).replace("'", "''")
    text += f"  {name}:{nl}    root: '{root_yaml}'{nl}"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    with os.fdopen(fd, "wb") as fh:
        fh.write(text.encode("utf-8"))
    os.replace(tmp, path)
    queue_dir = root / DEFAULT_QUEUE_DIR
    queue_dir.mkdir(parents=True, exist_ok=True)
    return name, queue_dir
