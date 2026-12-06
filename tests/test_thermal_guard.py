"""Config ``gpu_temp_max_c``: GPU tasks wait while a GPU is too hot (with hysteresis)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tqdaemon import errors as tqerr
from tqdaemon import filters


@pytest.fixture(autouse=True)
def _reset() -> None:
    filters._THERMAL_HOT.clear()


def _node(temp: float) -> filters.Node:
    return filters.Node(node_id="n", gpus=[{"temperature_c": temp}])


def _ctx(limit: float, force: bool = False) -> SimpleNamespace:
    return SimpleNamespace(gpu_temp_max_c=limit, force=force)


def test_off_at_zero_and_cpu_tasks_unaffected() -> None:
    assert filters.filter_thermal(_node(99), _ctx(0), gpu=8).ok
    assert filters.filter_thermal(_node(99), _ctx(80), gpu=0).ok


def test_hot_blocks_then_hysteresis() -> None:
    out = filters.filter_thermal(_node(85), _ctx(80), gpu=8)
    assert not out.ok and out.code == tqerr.BLOCK_THERMAL
    assert not filters.filter_thermal(_node(78), _ctx(80), gpu=8).ok  # still hot until below 77
    assert filters.filter_thermal(_node(76), _ctx(80), gpu=8).ok
    assert filters.filter_thermal(_node(79), _ctx(80), gpu=8).ok  # cool again: below the limit admits


def test_force_and_temp_c_key() -> None:
    assert filters.filter_thermal(_node(95), _ctx(80, force=True), gpu=8).ok
    node = filters.Node(node_id="w", gpus=[{"temp_c": 90}])
    assert not filters.filter_thermal(node, _ctx(80), gpu=8).ok
