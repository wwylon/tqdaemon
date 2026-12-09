"""The line that names why a run failed, and artifact facts in task results."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tqdaemon.log_issues import extract_error_excerpt
from tqdaemon.mcp_server import _artifact_facts


@pytest.mark.parametrize(
    ("lines", "excerpt"),
    [
        (["Traceback (most recent call last):", '  File "a.py", line 1', "    x()", "KeyError: 'x'"], "KeyError: 'x'"),
        (
            ["ok", "torch.cuda.OutOfMemoryError: CUDA out of memory.", "error: later"],
            "torch.cuda.OutOfMemoryError: CUDA out of memory.",
        ),
        (["thread 'main' panicked at src/main.rs:3"], "thread 'main' panicked at src/main.rs:3"),
        (["a.cpp:1:2: error: expected ';'"], "a.cpp:1:2: error: expected ';'"),
        (["0 errors, all fine", "terror alert"], None),
    ],
)
def test_extract_error_excerpt(lines: list[str], excerpt: str | None) -> None:
    assert extract_error_excerpt(lines) == excerpt


def test_artifact_facts(tmp_path: Path) -> None:
    small = tmp_path / "r.json"
    small.write_bytes(b'{"acc": 1}')
    assert _artifact_facts(small) == {
        "size": 10,
        "sha256": hashlib.sha256(b'{"acc": 1}').hexdigest(),
        "text": '{"acc": 1}',
    }
    binary = tmp_path / "w.bin"
    binary.write_bytes(b"0" * 10)
    assert "text" not in _artifact_facts(binary)
    assert _artifact_facts(tmp_path) == {} and _artifact_facts(tmp_path / "none") == {}
