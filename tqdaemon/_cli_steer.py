"""``tq steer``: show and change which project gets free slots first."""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from tqdaemon._cli_helpers import EXIT_UNREACHABLE, _db, master_mutation
from tqdaemon.config import load_projects
from tqdaemon.db import open_db
from tqdaemon.dt_utils import parse_utc
from tqdaemon.steer import SteerError
from tqdaemon.steer_ops import clear, set_levels
from tqdaemon.steer_view import build_steering

USAGE = (
    "Usage: tq steer [<project> first|boost|normal|throttle|idle|hold] [--tasks N] [--for 2h | --until-empty]\n"
    "       tq steer --clear"
)
_UNITS = {"m": 60, "h": 3600, "d": 86400}


def _seconds(text: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([mhd])", text.strip().lower())
    if not m or float(m[1]) <= 0:
        raise SteerError(f"--for wants a time such as 30m, 2h or 1d, not {text!r}")
    return float(m[1]) * _UNITS[m[2]]


def _parse(rest: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    words: list[str] = []
    args = iter(a for raw in rest for a in (raw.split("=", 1) if raw.startswith("--") else [raw]))
    for a in args:
        if a == "--until-empty":
            out["until_empty"] = True
        elif a in ("--tasks", "--for"):
            value = next(args, "")
            if a == "--for":
                out["until_ts"] = time.time() + _seconds(value)
            elif value.isdigit() and int(value) > 0:
                out["max_tasks"] = int(value)
            else:
                raise SteerError("--tasks wants a number from 1")
        elif a.startswith("-"):
            raise SteerError(f"unknown option {a}")
        else:
            words.append(a)
    if len(words) != 2:
        raise SteerError("give a project and a level")
    return {"project": words[0], "level": words[1], **out}


def _show(home: Path) -> int:
    db = open_db(_db(home))
    try:
        data = build_steering(db, {n: p.set_path for n, p in load_projects(home).items()})
    finally:
        db.close()
    rows = [r for r in data["projects"] if r["running"] or r["waiting"] or r["level"] != "normal"]
    print(f"{'Project':<28} {'Level':<9} {'Running':>7} {'Waiting':>7} {'CPU 24h':>8}  Ends / queue done")
    for r in sorted(rows, key=lambda r: (r["level"] == "normal", -r["waiting"], r["project"])):
        level = r["level"] + (f" x{r['max_tasks']}" if r["max_tasks"] else "")
        notes = []
        if r["until_ts"]:
            notes.append("until " + time.strftime("%a %H:%M", time.localtime(r["until_ts"])))
        elif r["until_empty"]:
            notes.append("until its queue is empty")
        end = parse_utc((r["done"] or {}).get("at"))
        if r["done"] and r["done"]["late"]:
            notes.append(f"queue done after {data['hours'] // 24} days")
        elif end:
            notes.append("queue done " + end.astimezone().strftime("%a %H:%M"))
        cpu = f"{r['cpu_pct']:.0f}%"
        print(
            f"{r['project']:<28} {level:<9} {r['running']:>7} {r['waiting']:>7} {cpu:>8}  {', '.join(notes)}".rstrip()
        )
    return 0


def cmd_steer(home: Path, rest: list[str]) -> int:
    if not rest:
        return _show(home)
    body: dict[str, Any] | None = None
    if rest != ["--clear"]:
        try:
            one = _parse(rest)
        except SteerError as exc:
            print(f"{exc}\n{USAGE}", file=sys.stderr)
            return 2
        if one["project"] not in load_projects(home):
            print(f"Unknown project '{one['project']}'.", file=sys.stderr)
            return 1
        body = {"changes": [one]}
    resp, mode = master_mutation(home, "/api/project-steer" + ("" if body else "/clear"), body=body)
    if mode == "unreachable":
        return EXIT_UNREACHABLE
    if mode == "offline":
        actor = os.environ.get("TQ_OPERATOR") or "cli"
        db = open_db(_db(home))
        try:
            if body:
                set_levels(db, body["changes"], actor=actor)
                resp = {"ok": True}
            else:
                resp = {"ok": True, "projects": clear(db, actor=actor)}
        except SteerError as exc:
            resp = {"error": str(exc)}
        finally:
            db.close()
    if not resp or not resp.get("ok"):
        print(f"Error: {(resp or {}).get('error', 'failed')}", file=sys.stderr)
        return 1
    if body:
        print(f"{body['changes'][0]['project']}: {body['changes'][0]['level']}. Running tasks go on.")
    else:
        print("Back to normal: " + (", ".join(resp.get("projects") or []) or "nothing was steered"))
    return 0
