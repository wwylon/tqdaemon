"""F-382: every POST route is classified for token scopes (write-allowed or deliberately admin-only)."""

from __future__ import annotations

from tqdaemon.operator_features import scope_allows
from tqdaemon.web import handler

# Changing the system itself, deleting things, or worker/master plumbing: admin (master auth_token) only.
ADMIN_ONLY_MARKERS = (
    "/api/config",
    "/api/tokens",
    "/api/workers",
    "/api/worker",
    "/api/project/relocate",
    "/api/project/rename",
    "/api/project/release",
    "/api/project/remove",
    "/api/remove",
    "/yaml",
    "/api/import",
    "/api/promote",
    "/api/archive",
    "/api/master",
    "/api/data/",
    "/api/transfer",
    "/api/sync",
    "/api/bundle",
    "/api/package",
    "/api/cli/",
    "/api/sleep",
    "/api/wake",
    "/api/register",
    "/api/alerts",
    "/api/system",
    "/api/schedule",
    "/api/runs/",
    "/api/message-subscriptions",
    "/api/submit",
    "/api/hygiene",
    "/api/prune",
    "/api/backup",
    "/api/set-limits",
    "/api/limits/",
    "/api/project-limits/",
    "/api/yield-master",
    "/api/notify/dead/",
    "/api/service/",
    "/api/audit/",
    "/api/checkpoints/restore",
)


def _sample(prefix: str, suffix: str) -> str:
    base = prefix if prefix.endswith("/") else prefix + "/"
    return f"{base}p/t{suffix}" if prefix == "/api/tasks/" else f"{base}p{suffix}"


def test_every_post_route_is_classified() -> None:
    unclassified = []
    paths = list(handler._POST_EXACT) + [_sample(p, s) for p, s, _ in handler._POST_PREFIX]
    for path in paths:
        if scope_allows("write", "POST", path):
            continue
        if any(m in path for m in ADMIN_ONLY_MARKERS):
            continue
        unclassified.append(path)
    assert not unclassified, f"POST routes neither write-allowed nor admin-listed: {unclassified}"


def test_claim_and_hint_reset_are_write() -> None:
    assert scope_allows("write", "POST", "/api/tasks/p/t/claim")
    assert scope_allows("write", "POST", "/api/tasks/p/t/hint-reset")
    assert not scope_allows("read", "POST", "/api/tasks/p/t/claim")
