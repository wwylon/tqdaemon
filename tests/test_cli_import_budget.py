"""F-351: ratchet on `import tqdaemon.cli` (every `tq` call pays it). Measured 2026-11-25: ~195 ms warm, ~590 ms with
cold bytecode. The audit's lazy-dispatch idea was not worth its churn; this keeps the cost from creeping up unnoticed."""

from __future__ import annotations

import subprocess
import sys
import time

BUDGET_SEC = 1.0  # on top of bare interpreter startup; a normal run is ~0.2 s, so this catches a 3-5x regression


def _run(code: str) -> float:
    t0 = time.perf_counter()
    subprocess.run([sys.executable, "-c", code], check=True)
    return time.perf_counter() - t0


def test_cli_import_stays_within_budget() -> None:
    import psutil
    import pytest

    if psutil.cpu_percent(interval=1.0) > 85:  # wall-clock timing means nothing on a saturated machine
        pytest.skip("machine is busy (CPU > 85%): the import-time budget cannot be measured now")
    _run("import tqdaemon.cli")  # warm bytecode
    # Subtract the interpreter's own startup so a busy machine (daemon syncing, antivirus) does not look like a regression.
    startup = min(_run("pass") for _ in range(3))
    cost = min(_run("import tqdaemon.cli") for _ in range(3)) - startup
    # Bare startup is ~0.05 s; when the disk or antivirus is saturated everything slows alike, so scale with it.
    budget = max(BUDGET_SEC, 20 * startup)
    assert cost < budget, f"import tqdaemon.cli costs {cost:.2f}s over interpreter startup (budget {budget:.2f}s)"


def test_cli_does_not_eagerly_import_heavy_optional_modules() -> None:
    code = (
        "import sys, tqdaemon.cli; "
        "heavy = [m for m in ('torch', 'numpy', 'pandas', 'winotify') if m in sys.modules]; "
        "print(','.join(heavy))"
    )
    out = subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, text=True).stdout.strip()
    assert out == "", f"eagerly imported: {out}"
