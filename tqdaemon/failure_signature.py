"""Classify terminal failures into transient vs deterministic (C-032).

Transient signatures may be auto-retried when ``max_attempts`` still allows;
deterministic ones fail-fast (stay ``failed`` until an operator retries).
"""

from __future__ import annotations

import re
from typing import Any

# Order matters: first match wins.
_TRANSIENT_PATTERNS: list[tuple[str, re.Pattern[str], str | None]] = [
    ("cuda_oom", re.compile(r"CUDA out of memory|torch\.cuda\.OutOfMemoryError", re.I), "vram"),
    ("oom", re.compile(r"\bOutOfMemoryError\b|\bMemoryError\b|Cannot allocate memory", re.I), "ram"),
    (
        "network",
        re.compile(r"Connection(?:Reset|Refused|Error)|Timed out|Temporary failure in name resolution", re.I),
        None,
    ),
    ("lock", re.compile(r"database is locked|SQLITE_BUSY|Resource temporarily unavailable", re.I), None),
    ("nfs", re.compile(r"Stale file handle|Input/output error", re.I), None),
]

_DETERMINISTIC_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("syntax", re.compile(r"SyntaxError|IndentationError|TabError")),
    ("import", re.compile(r"ModuleNotFoundError|ImportError")),
    ("missing_file", re.compile(r"FileNotFoundError|No such file or directory|errno 2\b", re.I)),
    ("assert", re.compile(r"AssertionError")),
    ("type", re.compile(r"TypeError|NameError|AttributeError|KeyError|ValueError|IndexError")),
    ("permission", re.compile(r"PermissionError|Permission denied", re.I)),
]

# Error codes that are already known-transient infra / resource stops.
_TRANSIENT_CODES = frozenset(
    {
        "tq.stop.ram",
        "tq.stop.vram",
        "tq.run.stalled",
        "tq.infra.worker_lost",
        "tq.infra.clock_jump",
        "tq.block.service_down",
    }
)


def classify_failure_signature(
    *,
    error_code: str | None = None,
    exit_code: int | None = None,
    excerpt: str | None = None,
) -> dict[str, Any]:
    """Return ``{kind, signature, retry, bump}``.

    ``kind`` is ``transient`` | ``deterministic`` | ``unknown``.
    ``bump`` is ``ram`` | ``vram`` | None when a resource bump may help.
    ``retry`` is True when auto-retry is appropriate (transient only).
    """
    text = (excerpt or "").strip()
    code = (error_code or "").strip()

    if code in _TRANSIENT_CODES:
        bump = "ram" if code == "tq.stop.ram" else ("vram" if code == "tq.stop.vram" else None)
        return {"kind": "transient", "signature": code, "retry": True, "bump": bump}

    if exit_code in (137, -9):
        return {"kind": "transient", "signature": "exit_oom_kill", "retry": True, "bump": "ram"}

    for sig, pat, bump in _TRANSIENT_PATTERNS:
        if text and pat.search(text):
            return {"kind": "transient", "signature": sig, "retry": True, "bump": bump}

    for sig, pat in _DETERMINISTIC_PATTERNS:
        if text and pat.search(text):
            return {"kind": "deterministic", "signature": sig, "retry": False, "bump": None}

    if code == "tq.run.nonzero" and not text:
        return {"kind": "unknown", "signature": code, "retry": False, "bump": None}
    if code:
        return {"kind": "unknown", "signature": code, "retry": False, "bump": None}
    return {"kind": "unknown", "signature": "unknown", "retry": False, "bump": None}
