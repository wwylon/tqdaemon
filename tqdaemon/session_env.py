"""Settings of a coding agent's session that must not reach the tasks.

``tq start`` typed by an agent gives the daemon the agent's environment, and every task inherits
it: the session's access tokens, and ``NoDefaultCurrentDirectoryInExePath``, with which Windows
does not find a program given by a relative path with forward slashes.
"""

from __future__ import annotations

from collections.abc import MutableMapping

_MARKER = "CLAUDECODE"
_NAMES = {"CLAUDECODE", "AI_AGENT", "CLAUDE_PID", "CLAUDE_EFFORT", "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
_PREFIXES = ("CLAUDE_CODE_", "CLAUDE_AGENT_SDK_", "CLAUDE_PREVIEW_")
# The user's own choices for tasks that run Claude Code themselves, not the session's.
_KEEP = {
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_GIT_BASH_PATH",
}


def drop_agent_session_env(environ: MutableMapping[str, str]) -> list[str]:
    """Remove the session's variables from ``environ``; returns their names.

    Does nothing outside an agent session, so variables that the user set for all programs stay.
    """
    if not environ.get(_MARKER):
        return []
    gone = [k for k in environ if (u := k.upper()) not in _KEEP and (u in _NAMES or u.startswith(_PREFIXES))]
    for key in gone:
        del environ[key]
    return sorted(gone)
