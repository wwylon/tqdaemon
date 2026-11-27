"""``tq messages``: list, acknowledge, check the effective configuration, send a test message."""

from __future__ import annotations

import json
from pathlib import Path

from tqdaemon._cli_helpers import EXIT_UNREACHABLE, EXIT_USAGE
from tqdaemon.flagparse import FlagError, parse_flags

_USAGE = (
    "Usage: tq messages list [--project P] [--channel C] [--all] [--limit N]\n"
    "       tq messages check <project>\n"
    "       tq messages test <project> [--channel C]\n"
    "       tq messages ack <id> | --all [--project P]\n"
    "       tq messages subscribe <project> <channel> [mask ...] [--min-severity S]   (no mask = unsubscribe)\n"
    "       tq messages broadcast <kind> --title T [--summary S] [--body B] [--severity S] [--project P ...]"
)


def _open(home: Path):
    from tqdaemon import config
    from tqdaemon.db import open_db

    return open_db(config.db_path(home))


def cmd_messages(home: Path, rest: list[str]) -> int:
    if not rest or rest[0] not in ("list", "check", "test", "ack", "subscribe", "broadcast"):
        print(_USAGE)
        return EXIT_USAGE
    sub, args = rest[0], rest[1:]
    handlers = {
        "list": _list, "check": _check, "test": _test, "ack": _ack, "subscribe": _subscribe, "broadcast": _broadcast,
    }  # fmt: skip
    try:
        return handlers[sub](home, args)
    except FlagError as exc:
        print(f"tq messages {sub}: {exc}")
        return EXIT_USAGE  # F-344: a usage error is 2 everywhere else in the CLI
    except ValueError as exc:
        print(f"tq messages {sub}: {exc}")
        return 1


def _list(home: Path, args: list[str]) -> int:
    from tqdaemon.messages import list_messages

    flags, pos = parse_flags(args, values=("project", "channel", "limit"), bools=("all",))
    if pos:
        print(_USAGE)
        return EXIT_USAGE
    conn = _open(home)
    try:
        items = list_messages(
            conn,
            project=flags.get("project"),
            channel=flags.get("channel"),
            include_acked=bool(flags.get("all")),
            limit=int(flags.get("limit") or 50),
        )
    finally:
        conn.close()
    if not items:
        print("No messages.")
        return 0
    for m in items:
        times = f" x{m['count']}" if m["count"] > 1 else ""
        ack = " [acked]" if m["acked_at"] else ""
        chans = ",".join(m["channels"] or []) or "-"
        print(f"{m['id']:>5}  {m['ts']}  {m['severity']:<6} {m['project']}/{m['kind']}{times}{ack}  -> {chans}")
        print(f"       {m['title']}" + (f" - {m['summary']}" if m["summary"] else ""))
    return 0


def _check(home: Path, args: list[str]) -> int:
    from tqdaemon.messages import check

    if len(args) != 1:
        print(_USAGE)
        return EXIT_USAGE
    rep = check(home, args[0])
    print(f"project {rep['project']} (root: {rep['root'] or 'not registered'})")
    for name, ch in rep["channels"].items():
        where = ch.get("path") or ch.get("url") or ""
        state = ""
        if "exists" in ch:
            state = "  [mailbox exists]" if ch["exists"] else "  [MISSING: messages are skipped until it exists]"
        mask = ",".join(ch["mask"]) or "(nothing)"
        print(
            f"  {name:<10} {ch['type']:<8} from {ch['defined_by']:<22} mask: {mask}  min: {ch['min_severity']}{state}"
        )
        if where:
            print(f"             {where}")
    for w in rep["warnings"]:
        print(f"  warning: {w}")
    return 0


def _test(home: Path, args: list[str]) -> int:
    from tqdaemon.messages import emit

    flags, pos = parse_flags(args, values=("channel",))
    if len(pos) != 1:
        print(_USAGE)
        return EXIT_USAGE
    only = [flags["channel"]] if flags.get("channel") else None
    msg = emit(
        home,
        "platform.test",
        pos[0],
        title="tq messages test",
        summary="Test message from `tq messages test`; safe to ignore.",
        dedupe_key=f"test:{__import__('time').time_ns()}",
        only_channels=only,
    )
    if msg is None:
        print("Could not send (no queue.db, or see the log).")
        return 1
    print(json.dumps(msg.get("deliveries") or {}, indent=2))
    return 0


def _ack(home: Path, args: list[str]) -> int:
    from tqdaemon.messages import ack_message

    flags, pos = parse_flags(args, values=("project",), bools=("all",))
    if flags.get("all") and not pos:
        return _ack_all(home, str(flags["project"]) if flags.get("project") else None)
    if len(pos) != 1 or not pos[0].isdigit() or flags.get("project"):
        print(_USAGE)
        return EXIT_USAGE
    from tqdaemon.master_client import via_master

    mid = int(pos[0])
    # F-344: with a master up the ack goes through it (audited, single writer); SQLite only when it is offline.
    api = via_master(home, "POST", f"/api/messages/{mid}/ack")
    if api is not None:
        if api.get("unreachable"):
            print(f"[ERROR] {api.get('error', 'master unreachable')}")
            return EXIT_UNREACHABLE
        ok = bool(api.get("ok"))
    else:
        conn = _open(home)
        try:
            ok = ack_message(conn, mid)
        finally:
            conn.close()
    print("acknowledged." if ok else "no such open message.")
    return 0 if ok else 1


def _ack_all(home: Path, project: str | None) -> int:
    from tqdaemon.master_client import via_master
    from tqdaemon.messages import ack_all

    path = "/api/messages/ack-all" + (f"?project={project}" if project else "")
    api = via_master(home, "POST", path)
    if api is not None:
        if api.get("unreachable"):
            print(f"[ERROR] {api.get('error', 'master unreachable')}")
            return EXIT_UNREACHABLE
        n = int(api.get("acked") or 0)
    else:
        conn = _open(home)
        try:
            n = ack_all(conn, project)
        finally:
            conn.close()
    print(f"acknowledged {n} message(s)" + (f" of {project}." if project else "."))
    return 0


def _subscribe(home: Path, args: list[str]) -> int:
    from tqdaemon.messages import set_subscription

    flags, pos = parse_flags(args, values=("min-severity",))
    if len(pos) < 2:
        print(_USAGE)
        return EXIT_USAGE
    project, channel, mask = pos[0], pos[1], pos[2:]
    try:
        eff = set_subscription(home, project, channel, mask, min_severity=str(flags.get("min-severity") or "info"))
    except ValueError as exc:
        print(f"tq messages subscribe: {exc}")
        return 1
    sub = eff.subs.get(channel)
    print(f"{project}: {channel} <- {', '.join(sub.mask) if sub and sub.mask else '(nothing)'}")
    return 0


def _broadcast(home: Path, args: list[str]) -> int:
    from tqdaemon.messages import KINDS, broadcast

    flags, pos = parse_flags(args, values=("title", "summary", "body", "severity"), repeat=("project",))
    if len(pos) != 1 or not flags.get("title"):
        print(_USAGE)
        return EXIT_USAGE
    if pos[0] not in KINDS:
        print(f"unknown kind {pos[0]!r}; known: {', '.join(sorted(KINDS))}")
        return EXIT_USAGE
    sent = broadcast(
        home, pos[0], title=str(flags["title"]), summary=str(flags.get("summary") or ""),
        body=str(flags.get("body") or ""), projects=list(flags.get("project") or []) or None,
        severity=str(flags["severity"]) if flags.get("severity") else None,
    )  # fmt: skip
    print(f"sent to {len(sent)} project(s)")
    return 0
