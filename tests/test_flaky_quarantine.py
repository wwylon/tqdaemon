"""Wave G: a quarantine (``@pytest.mark.flaky``) is temporary - it names a reason and a date and expires after 30 days."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_AGE_DAYS = 30


def test_every_quarantine_is_dated_and_recent() -> None:
    bad = []
    for p in sorted((ROOT / "tests").glob("test_*.py")):
        if p.name == "test_flaky_quarantine.py":
            continue
        for m in re.finditer(r"@pytest\.mark\.flaky(\([^)]*\))?", p.read_text(encoding="utf-8")):
            args = m.group(1) or ""
            since = re.search(r'since="(\d{4}-\d{2}-\d{2})"', args)
            if not since or "reason=" not in args:
                bad.append(f'{p.name}: flaky marker needs since="YYYY-MM-DD" and reason=')
                continue
            age = (date.today() - date.fromisoformat(since.group(1))).days
            # F-430: a future `since` never ages out with age>30 alone.
            if age < 0:
                bad.append(f"{p.name}: flaky since= is in the future ({since.group(1)})")
            elif age > MAX_AGE_DAYS:
                bad.append(f"{p.name}: quarantined {age} days ago - fix the test or delete it")
    assert not bad, bad
