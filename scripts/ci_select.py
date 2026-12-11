#!/usr/bin/env python3
"""Change-aware test selection for ``scripts/ci.ps1 -Incremental``.

    python scripts/ci_select.py plan --lane full     # JSON: {"mode": "skip"|"partial"|"full", "tests": [...], "reason": ...}
    python scripts/ci_select.py record --lane full   # after a passing run: remember the inputs it passed on

The baseline (``.ci-cache/baseline-<lane>.json``) holds a hash per input file from the last *passing* run of that
lane. A run with identical inputs is skipped. A run where only ``tqdaemon/*.py`` or ``tests/test_*.py`` changed runs
the tests that import the changed modules (``select_tests.py``) plus the tests that failed last time. Anything else
(dependencies, fixtures, conftest, JS, scripts) or a selection that hits the cap runs the whole lane.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from select_tests import MAX_FILES, select  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".ci-cache"
INPUT_DIRS = ("tqdaemon", "tests", "fixtures", "clients", "examples", "scripts")
INPUT_FILES = ("pyproject.toml", "uv.lock", "package.json", "package-lock.json")
SKIP_PARTS = {"__pycache__", "node_modules", ".pytest_cache"}


def input_hashes(root: Path = ROOT) -> dict[str, str]:
    out: dict[str, str] = {}
    paths = [root / f for f in INPUT_FILES]
    for d in INPUT_DIRS:
        base = root / d
        if base.is_dir():
            paths.extend(p for p in base.rglob("*") if p.is_file())
    for p in paths:
        if not p.is_file() or SKIP_PARTS.intersection(p.parts) or p.suffix == ".pyc":
            continue
        rel = p.relative_to(root).as_posix()
        out[rel] = hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return out


def last_failed_files(root: Path = ROOT) -> list[str]:
    path = root / ".pytest_cache" / "v" / "cache" / "lastfailed"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    files = {k.split("::", 1)[0] for k in data if k.startswith("tests/")}
    return sorted(f for f in files if (root / f).is_file())


def _narrow(rel: str) -> bool:
    """A change that import-based selection can cover."""
    if rel.startswith("tests/"):
        name = rel.rsplit("/", 1)[-1]
        return name.startswith("test_") and name.endswith(".py")
    return rel.startswith("tqdaemon/") and rel.endswith(".py")


def plan(lane: str, root: Path = ROOT) -> dict[str, object]:
    base_path = root / ".ci-cache" / f"baseline-{lane}.json"
    try:
        base = json.loads(base_path.read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError):
        return {"mode": "full", "tests": [], "reason": "no passing baseline for this lane"}
    now = input_hashes(root)
    changed = sorted(k for k in set(base) | set(now) if base.get(k) != now.get(k))
    failed = last_failed_files(root)
    if not changed and not failed:
        return {"mode": "skip", "tests": [], "reason": "inputs identical to the last passing run"}
    # A deleted test needs nothing; a deleted module (or any non-module change) runs everything.
    wide = [c for c in changed if not (c.startswith("tests/") and c not in now) and (not _narrow(c) or c not in now)]
    if wide:
        return {"mode": "full", "tests": [], "reason": f"{len(wide)} non-module change(s), e.g. {wide[0]}"}
    picked = select([c for c in changed if c in now], root / "tests")
    if len(picked) >= MAX_FILES:
        return {"mode": "full", "tests": [], "reason": "change touches too many tests"}
    tests = sorted(set(picked) | set(failed))
    if not tests:
        return {"mode": "skip", "tests": [], "reason": f"{len(changed)} change(s), no test imports them"}
    return {"mode": "partial", "tests": tests, "reason": f"{len(changed)} changed file(s), {len(failed)} failed before"}


def record(lane: str, root: Path = ROOT) -> None:
    cache = root / ".ci-cache"
    cache.mkdir(exist_ok=True)
    (cache / f"baseline-{lane}.json").write_text(json.dumps({"files": input_hashes(root)}) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["plan", "record"])
    ap.add_argument("--lane", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "plan":
        print(json.dumps(plan(args.lane)))
    else:
        record(args.lane)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
