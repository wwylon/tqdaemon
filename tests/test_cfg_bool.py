"""F-414: cfg_bool must not treat string \"0\" as True."""

from __future__ import annotations

from tqdaemon.config import cfg_bool


def test_cfg_bool_string_zero_is_false() -> None:
    assert cfg_bool({"notify_allow_remote": "0"}, "notify_allow_remote") is False
    assert cfg_bool({"notify_allow_remote": "false"}, "notify_allow_remote") is False
    assert cfg_bool({"notify_allow_remote": "no"}, "notify_allow_remote") is False
    assert cfg_bool({"notify_allow_remote": "off"}, "notify_allow_remote") is False
    assert cfg_bool({"notify_allow_remote": ""}, "notify_allow_remote") is False


def test_cfg_bool_truthy_forms() -> None:
    assert cfg_bool({"notify_allow_remote": "1"}, "notify_allow_remote") is True
    assert cfg_bool({"notify_allow_remote": "true"}, "notify_allow_remote") is True
    assert cfg_bool({"notify_allow_remote": 1}, "notify_allow_remote") is True
    assert cfg_bool({"notify_allow_remote": True}, "notify_allow_remote") is True


def test_cfg_bool_int_zero_and_default() -> None:
    assert cfg_bool({"notify_allow_remote": 0}, "notify_allow_remote") is False
    assert cfg_bool({}, "notify_allow_remote") is False
    assert cfg_bool({}, "service_probe_background", True) is True
    assert cfg_bool(None, "x", True) is True


def test_python_bool_trap_that_cfg_bool_fixes() -> None:
    assert bool("0") is True
    assert cfg_bool({"k": "0"}, "k") is False
