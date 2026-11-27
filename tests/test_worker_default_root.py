"""F-307: worker project checkouts have no machine-specific default root."""

from __future__ import annotations

import inspect

import tqdaemon.worker as worker


def test_no_personal_paths_in_worker_setup() -> None:
    src = inspect.getsource(worker)
    assert '"antigravity"' not in src  # no <portfolio-root> default
    assert "test_tq_worker" not in src
    assert "TQ_WORKER_PROJECTS_ROOT" in src
