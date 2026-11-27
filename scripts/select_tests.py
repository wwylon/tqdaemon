#!/usr/bin/env python3
"""Print the test files that import any of the given source files (used by .githooks/pre-commit).

    python scripts/select_tests.py tqdaemon/yaml_sync.py tqdaemon/web/handler.py

A source file ``tqdaemon/a/b.py`` is matched by ``import tqdaemon.a.b``, ``from tqdaemon.a.b import``,
``from tqdaemon.a import b`` and ``from tqdaemon import b`` (for top-level modules). A changed test file selects itself.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_FILES = 60  # a commit touching a core module would otherwise select half the suite


def patterns_for(src: str) -> list[re.Pattern[str]]:
    rel = Path(src).with_suffix("")
    parts = [p for p in rel.parts if p != "__init__"]
    if not parts or parts[0] != "tqdaemon":
        return []
    dotted = ".".join(parts)
    pats = [rf"\bimport\s+{re.escape(dotted)}\b", rf"\bfrom\s+{re.escape(dotted)}\s+import\b"]
    if len(parts) >= 2:
        parent, leaf = ".".join(parts[:-1]), parts[-1]
        pats.append(rf"\bfrom\s+{re.escape(parent)}\s+import\b[^\n]*\b{re.escape(leaf)}\b")
    return [re.compile(p) for p in pats]


def select(sources: list[str], tests_dir: Path | None = None) -> list[str]:
    tests_dir = tests_dir or ROOT / "tests"
    changed_tests = sorted({s.replace("\\", "/") for s in sources if Path(s).name.startswith("test_")})
    pats = [p for s in sources if not Path(s).name.startswith("test_") for p in patterns_for(s.replace("\\", "/"))]
    scored: list[tuple[int, str]] = []
    if pats:
        for test in sorted(tests_dir.glob("test_*.py")):
            try:
                text = test.read_text(encoding="utf-8")
            except OSError:
                continue
            hits = sum(len(p.findall(text)) for p in pats)
            if hits:
                scored.append((hits, f"tests/{test.name}"))
    # Wave G: keep the tests that use the changed modules most (the old alphabetical cut dropped test_s* onwards).
    ranked = [name for _, name in sorted(scored, key=lambda x: (-x[0], x[1])) if name not in changed_tests]
    return sorted(changed_tests + ranked[: max(0, MAX_FILES - len(changed_tests))])


def main(argv: list[str]) -> int:
    print("\n".join(select(argv)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
