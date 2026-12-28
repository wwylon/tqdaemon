"""The daemon and workers do not hand a coding agent's session settings to tasks."""

import os
from pathlib import Path

import pytest

from tqdaemon import _cli_worker, daemon
from tqdaemon.session_env import drop_agent_session_env

SESSION = {
    "CLAUDECODE": "1",
    "CLAUDE_CODE_MESSAGING_TOKEN": "x",
    "CLAUDE_AGENT_SDK_VERSION": "1",
    "AI_AGENT": "x",
    "NoDefaultCurrentDirectoryInExePath": "1",
}


def test_session_settings_go_and_the_rest_stays() -> None:
    own = {"PATH": "p", "CLAUDE_CODE_OAUTH_TOKEN": "mine", "CLAUDE_CONFIG_DIR": "d", "HF_HOME": "h"}
    env = {**SESSION, **own}
    assert drop_agent_session_env(env) == sorted(SESSION)
    assert env == own


def test_outside_an_agent_session_nothing_changes() -> None:
    env = {"NoDefaultCurrentDirectoryInExePath": "1", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "9"}
    assert drop_agent_session_env(env) == [] and len(env) == 2


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> None:
    # monkeypatch puts the earlier values back, also for what the code removes.
    for key, value in SESSION.items():
        monkeypatch.setenv(key, value)


def _left() -> list[str]:
    return [k for k in SESSION if k in os.environ]


def test_daemon_starts_without_session_settings(session, monkeypatch, tmp_path: Path) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(daemon, "run_daemon", lambda *a, **k: seen.append(_left()))
    monkeypatch.setattr(daemon.sys, "stdout", _Std())
    monkeypatch.setattr(daemon.sys, "stderr", _Std())
    daemon.main(["--home", str(tmp_path)])
    assert seen == [[]]


def test_worker_starts_without_session_settings(session, monkeypatch, tmp_path: Path) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr("tqdaemon.worker.run_worker", lambda *a, **k: seen.append(_left()))
    _cli_worker.cmd_worker_start(tmp_path, "http://127.0.0.1:1", "w")
    assert seen == [[]]


class _Std:
    """main() wraps ``.buffer`` of both streams."""

    def __init__(self) -> None:
        import io

        self.buffer = io.BytesIO()

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None: ...
