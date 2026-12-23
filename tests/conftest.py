"""Pytest fixtures for master–worker tests."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.helpers.master_worker import make_handler_env


@pytest.fixture(scope="session")
def migrated_db_template(tmp_path_factory) -> Path:
    """C-041: one migrated empty DB per session; tests copy it instead of re-migrating."""
    from tqdaemon.db import open_db

    path = tmp_path_factory.mktemp("db_template") / "template.db"
    open_db(path).close()
    return path


@pytest.fixture
def fresh_migrated_db(migrated_db_template: Path, tmp_path: Path):
    """Per-test copy of the session template DB (migrate=False)."""
    from tqdaemon.db import open_db

    dest = tmp_path / "queue.db"
    shutil.copy2(migrated_db_template, dest)
    conn = open_db(dest, migrate=False)
    yield conn
    conn.close()


@pytest.fixture
def mw_home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("TQDAEMON_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def mw_handler(mw_home: Path):
    HandlerClass, db, home = make_handler_env(mw_home)
    yield HandlerClass, db, home
    db.close()


@pytest.fixture(autouse=True, scope="session")
def _isolated_state_home(tmp_path_factory):
    """Wave G: no test may read or write the operator's live ~/.tqdaemon (only 29 of ~350 files set a home).

    Every test starts with a throwaway home and no master/token from the developer's shell; tests that need their
    own home still set TQDAEMON_HOME themselves (monkeypatch wins over this).
    """
    import os

    home = tmp_path_factory.mktemp("tq_state_home")
    saved = {
        k: os.environ.get(k)
        for k in ("TQDAEMON_HOME", "TASKQUEUE_HOME", "TQ_MASTER", "TQ_AUTH_TOKEN", "TQ_TASK_CPU_PRIORITY", "TQ_NO_NVML")
    }
    os.environ["TQDAEMON_HOME"] = str(home)
    # Test tasks run at normal priority: below_normal children starve behind the parallel suite.
    os.environ["TQ_TASK_CPU_PRIORITY"] = "normal"
    os.environ["TASKQUEUE_HOME"] = str(home)
    # GPU probes go through nvidia-smi in tests (they stub it); NVML is tested with a fake in test_nvml_probe.py.
    os.environ["TQ_NO_NVML"] = "1"
    os.environ.pop("TQ_MASTER", None)
    os.environ.pop("TQ_AUTH_TOKEN", None)
    yield home
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(autouse=True)
def _reset_master_instance_id():
    """run_daemon() sets a process-global holder id; keep it from leaking across tests."""
    from tqdaemon import db as _db
    from tqdaemon import lease as _lease

    _db.set_master_instance_id(None)
    _lease._yield_until = 0.0  # /api/yield-master back-off is process-global too
    yield
    _db.set_master_instance_id(None)
    _lease._yield_until = 0.0


@pytest.fixture(autouse=True)
def _no_yaml_write_settle(monkeypatch):
    """Tests write a YAML and sync it at once; the 2 s mid-save window (yaml_sync.WRITE_SETTLE_SEC) is off by default."""
    from tqdaemon import yaml_sync

    monkeypatch.setattr(yaml_sync, "WRITE_SETTLE_SEC", 0.0)


@pytest.fixture(autouse=True)
def _reset_process_caches():
    """Module-level caches (parsed YAML, resolved paths, probe results, dedupe memory ...) must not leak between
    tests: they made results depend on test order. The list lives in tqdaemon/_caches.py."""
    from tqdaemon import _caches

    _caches.clear_all()
    yield
    _caches.clear_all()


def pytest_collection_modifyitems(config, items):
    """Auto-mark the node-driven web UI tests so `pytest -m "not js"` is a fast Python-only loop."""
    for item in items:
        if item.fspath.basename.startswith("test_js_"):
            item.add_marker(pytest.mark.js)
