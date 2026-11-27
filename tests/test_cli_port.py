"""F-358: `tq port` prints the configured port and can suggest a free one."""

from __future__ import annotations

import socket
from pathlib import Path

from tqdaemon.cli import _cmd_port
from tqdaemon.netutil import free_port


def test_tq_port_prints_web_port(tmp_path: Path, capsys) -> None:
    assert _cmd_port(tmp_path, []) == 0
    assert capsys.readouterr().out.strip() == "8765"  # default when no config exists


def test_free_port_is_actually_free() -> None:
    p = free_port()
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", p))
    finally:
        s.close()


def test_free_port_skips_a_held_port() -> None:
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    port = held.getsockname()[1]
    try:
        assert free_port(port, port + 3) != port
    finally:
        held.close()
