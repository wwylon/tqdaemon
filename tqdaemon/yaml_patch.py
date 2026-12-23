"""Safe YAML field patches for operator_queue task files."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from tqdaemon.fsutil import atomic_write_text

DROP_DEPS_KEY = "drop_dependencies"  # not a YAML key: removes entries from depends_on

ALLOWED_PATCH_KEYS = frozenset(
    {
        DROP_DEPS_KEY,
        "priority",
        "enabled",
        "wall_clock_cap_sec",
        "max_attempts",
        "auto_retry_on_cap",
        "max_auto_retries",
    }
)

_INT_KEYS = frozenset({"priority", "wall_clock_cap_sec", "max_attempts", "max_auto_retries"})

_MATRIX_KEY = re.compile(r"^matrix\s*:", re.MULTILINE)
_BASE_ID = re.compile(r"^task_id\s*:\s*[\"']?([^\"'#\s]+)", re.MULTILINE)
_DOC_SEP = re.compile(r"^---[ \t]*\r?$", re.MULTILINE)


def _target_span(text: str, task_id: str | None) -> tuple[int, int]:
    """Return the (start, end) of the YAML document holding ``task_id``.

    A single-document file (or no ``task_id``) is the whole text. In a
    multi-document file only the document whose top-level ``task_id:`` matches
    is edited; no match raises ``ValueError`` so other documents are never touched.
    """
    cuts = [m.span() for m in _DOC_SEP.finditer(text)]
    if not task_id:
        return 0, len(text)
    if not cuts:
        # A matrix file expands to many tasks sharing one document: patching it for a single
        # variant id would silently change every variant, so only the base task_id may edit it.
        if _MATRIX_KEY.search(text):
            m = _BASE_ID.search(text)
            if not m or m.group(1) != task_id:
                raise ValueError(
                    f"task_id {task_id!r} is a matrix variant; patch the base task "
                    f"{m.group(1) if m else '(file stem)'!r} to change all variants"
                )
        return 0, len(text)
    starts = [0] + [end for _, end in cuts]
    ends = [begin for begin, _ in cuts] + [len(text)]
    pat = re.compile(rf"^task_id\s*:\s*[\"']?{re.escape(task_id)}[\"']?\s*(#.*)?$", re.MULTILINE)
    for start, end in zip(starts, ends):
        if pat.search(text, start, end):
            return start, end
    raise ValueError(f"task_id {task_id!r} not found as a document in this file")


def _drop_dependencies(text: str, refs: Any) -> str:
    """``text`` without the given ``depends_on`` entries; every other line stays as it is.

    The result is parsed and compared, so an unusual layout raises instead of damaging the file.
    """
    drop = {r.strip() for r in refs.split(",")} if isinstance(refs, str) else {str(r) for r in refs or []}
    before = yaml.safe_load(text)
    deps = before.get("depends_on") if isinstance(before, dict) else None
    deps = [deps] if isinstance(deps, str) else deps
    if not isinstance(deps, list):
        raise ValueError("this task has no depends_on list")
    missing = sorted(drop - {str(d) for d in deps})
    if missing or not drop:
        raise ValueError(f"not in depends_on: {', '.join(missing) or '(nothing given)'}")
    kept = [str(d) for d in deps if str(d) not in drop]
    lines = text.splitlines(keepends=True)
    start = next(i for i, ln in enumerate(lines) if re.match(r"depends_on\s*:", ln))
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end][0] in " \t-#]"):
        end += 1
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].startswith("#")):
        end -= 1  # blank lines and comments before the next key belong to that key
    block = [ln for ln in lines[start + 1 : end] if ln.lstrip().startswith("- ")]
    if kept and block:
        new = [lines[start]] + [
            ln
            for ln in lines[start + 1 : end]
            if not (ln.lstrip().startswith("- ") and str(yaml.safe_load(ln.strip())[0]) in drop)
        ]
    else:
        new = [f"depends_on: {json.dumps(kept)}\n"]
    out = "".join(lines[:start] + new + lines[end:])
    if yaml.safe_load(out) != {**before, "depends_on": kept}:
        raise ValueError("depends_on has a layout that cannot be edited safely; edit the YAML file by hand")
    return out


def patch_task_yaml(path: Path, updates: dict[str, Any], task_id: str | None = None) -> list[str]:
    """Apply allowed key updates to a YAML file. Returns list of applied keys.

    ``task_id`` selects the document in a multi-document file. The write is atomic.
    """
    unknown = sorted(set(updates) - ALLOWED_PATCH_KEYS)
    if unknown:
        raise ValueError(f"unsupported patch keys: {', '.join(unknown)}")
    raw = path.read_bytes().decode("utf-8")
    crlf = "\r\n" in raw  # keep the file's line ends: changing them all marks every line as edited in git
    full = raw.replace("\r\n", "\n")
    lo, hi = _target_span(full, task_id)
    text = full[lo:hi]
    applied: list[str] = []
    for key, value in updates.items():
        if key == DROP_DEPS_KEY:
            text = _drop_dependencies(text, value)
            applied.append(key)
            continue
        if isinstance(value, str) and ("\n" in value or "\r" in value):
            raise ValueError(f"invalid {key}: newlines not allowed")
        if key in ("enabled", "auto_retry_on_cap"):
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a boolean")
            val_str = "true" if value else "false"
        elif key in _INT_KEYS:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{key} must be an integer")
            val_str = str(value)
        else:
            val_str = str(value)
        pattern = re.compile(rf"^{re.escape(key)}\s*:\s*.*$", re.MULTILINE)
        if pattern.search(text):
            text = pattern.sub(f"{key}: {val_str}", text, count=1)
        else:
            if not text.endswith("\n"):
                text += "\n"
            text += f"{key}: {val_str}\n"
        applied.append(key)
    out = full[:lo] + text + full[hi:]
    atomic_write_text(path, out.replace("\n", "\r\n") if crlf else out)
    return applied
