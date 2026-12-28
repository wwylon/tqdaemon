"""Project messaging: what tqdaemon tells a project, and where each project wants to hear it.

A **message** has a ``kind`` (``task.failed``, ``hint.ram_outlier``, ``project.renamed`` ...), a severity
(``info`` / ``warn`` / ``action``) and a short markdown body. A **channel** is a named destination
(``dir`` = one file per message, e.g. an inbox folder; ``webhook``; ``jsonl``; ``mcp``; ``ui``; ``command``).
A **subscription** is ``{channel, mask, min_severity}``: the mask lists the kinds / groups the channel gets.

Subscriptions are layered (low -> high): built-in default, operator ``<home>/messaging.yaml``, the
``messages:`` key of the project's ``projects.yaml`` entry, the project-owned
``<root>/.tqdaemon/project.yaml`` and, per task, ``notify:`` in the task YAML. A project file is untrusted
input, so it may only define safe channels (see ``validate_channel``). Full reference: ``docs/messaging.md``.

``emit`` never raises and never blocks scheduling; it stores the message (the ``messages`` table is also what
the ``mcp`` / ``ui`` channels read) and pushes it to the push channels.
"""

from __future__ import annotations

import contextlib
import fnmatch
import functools
import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from tqdaemon import errors as tqerr
from tqdaemon._caches import bounds_maxsize, put_bounded
from tqdaemon._time import parse_iso
from tqdaemon.config import cfg_bool, limit_notes, load_projects
from tqdaemon.jsonutil import json_list, parse_json_obj
from tqdaemon.rows import row_resources

log = logging.getLogger("tqdaemon.messages")

SEVERITIES = ("info", "warn", "action")
_SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
PRIORITY_DEFAULT = {"action": "P1", "warn": "P2", "info": "P3"}
CHANNEL_TYPES = ("jsonl", "dir", "webhook", "mcp", "ui", "command", "toast", "stdout")
PROJECT_SAFE_TYPES = frozenset({"jsonl", "dir", "webhook", "mcp", "ui", "toast", "stdout"})  # from a project-owned file
WEBHOOK_FORMATS = ("generic", "slack", "discord", "telegram", "ntfy")
TELEGRAM_URL = "https://api.telegram.org/bot{{env:{name}}}/sendMessage"
DIR_FORMATS = ("markdown-fm", "json")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_MAX_BODY = 4000


@dataclass(frozen=True)
class KindInfo:
    group: str
    severity: str
    title: str


KINDS: dict[str, KindInfo] = {
    "task.completed": KindInfo("task", "info", "Task completed"),
    "task.failed": KindInfo("task", "warn", "Task failed"),
    "task.stopped": KindInfo("task", "warn", "Task stopped by tqdaemon"),
    "task.frozen": KindInfo("task", "warn", "Task frozen"),
    "task.blocked_long": KindInfo("task", "info", "Task blocked for a long time"),
    "task.hung": KindInfo("task", "warn", "Task hung on a worker"),
    "task.started": KindInfo("task", "info", "Task started"),
    "task.preempted": KindInfo("task", "warn", "Run paused for a higher-priority task"),
    "task.retrying": KindInfo("task", "info", "Run failed or hit its cap; tq re-queued the task"),
    "task.overdue": KindInfo("task", "warn", "Run is taking much longer than usual"),
    "hint.ram_outlier": KindInfo("advice", "warn", "RAM hint looks like an outlier"),
    "hint.ram_stops": KindInfo("advice", "warn", "Task was stopped for host RAM several times"),
    "hint.ram_declared_off": KindInfo("advice", "warn", "Declared RAM differs a lot from measured peaks"),
    "advice.no_progress": KindInfo("advice", "warn", "Long run reported no progress"),
    "advice.not_restartable": KindInfo("advice", "warn", "Long run may have lost its work"),
    "spec.warning": KindInfo("advice", "warn", "Task YAML warning"),
    "spec.invalid": KindInfo("advice", "action", "Task YAML rejected"),
    "dep.broken": KindInfo("advice", "warn", "Dependency target missing"),
    "sync.error": KindInfo("advice", "warn", "Queue folder sync error"),
    "project.renamed": KindInfo("project", "action", "Project renamed"),
    "project.relocated": KindInfo("project", "action", "Project folder moved"),
    "project.paused": KindInfo("project", "info", "Project paused"),
    "project.frozen": KindInfo("project", "info", "Project frozen"),
    "project.limit_hit": KindInfo("project", "warn", "Project limit reached"),
    "project.idle": KindInfo("project", "info", "Project queue is idle"),
    "project.gpu_hot": KindInfo("project", "warn", "GPU tasks held: GPU too hot"),
    "project.triage_failed": KindInfo("project", "action", "Old failed tasks need triage"),
    "platform.deprecation": KindInfo("platform", "warn", "tqdaemon deprecation"),
    "platform.contract_change": KindInfo("platform", "action", "tqdaemon contract change"),
    "platform.drain": KindInfo("platform", "info", "Daemon is draining"),
    "platform.shutdown": KindInfo("platform", "info", "Daemon is shutting down"),
    "platform.port_conflict": KindInfo("platform", "action", "Another program shares the tq daemon's port"),
    "platform.test": KindInfo("platform", "info", "Test message (tq messages test)"),
    "run.anomaly": KindInfo("run", "warn", "Unusual run"),
    "run.progress_stalled": KindInfo("run", "warn", "Run progress stalled"),
    "run.gpu_unused": KindInfo("run", "warn", "GPU task is not using the GPU"),
    "run.gpu_low_util": KindInfo("run", "warn", "GPU task keeps the GPU mostly idle"),
    "run.gpu_throttled": KindInfo("run", "warn", "GPU power limit is below normal"),
}
GROUPS = tuple(sorted({k.group for k in KINDS.values()}))

#: What `ui` and `mcp` get when nothing is configured: problems and project/platform news, not every success.
DEFAULT_MASK = (
    "task.failed", "task.stopped", "task.frozen", "task.overdue", "task.preempted", "advice", "project", "platform", "run",
    "-platform.drain", "-platform.shutdown", "-project.idle",
)  # fmt: skip


# --------------------------------------------------------------------------------------------- masks


def kind_group(kind: str) -> str:
    info = KINDS.get(kind)
    return info.group if info else kind.split(".", 1)[0]


def mask_matches(mask: tuple[str, ...] | list[str], kind: str, severity: str, min_severity: str = "info") -> bool:
    """True when ``kind`` is selected by ``mask`` (group, exact kind, glob, ``*``; ``-x`` excludes) at that severity."""
    if _SEV_RANK.get(severity, 0) < _SEV_RANK.get(min_severity, 0):
        return False
    group = kind_group(kind)
    selected = False
    for raw in mask:
        item = str(raw).strip()
        if not item:
            continue
        negated = item.startswith("-")
        pattern = item[1:] if negated else item
        hit = pattern in ("*", group, kind) or fnmatch.fnmatchcase(kind, pattern)
        if negated and hit:
            return False
        selected = selected or (hit and not negated)
    return selected


@dataclass(frozen=True)
class Sub:
    channel: str
    mask: tuple[str, ...]
    min_severity: str = "info"
    source: str = ""


def _parse_subs(raw: Any, source: str, warnings: list[str]) -> list[Sub]:
    out: list[Sub] = []
    if raw is False:  # `notify: false` -> everything off (jsonl/ui bookkeeping still happens)
        return [Sub("*", (), "info", source)]
    if raw is None:
        return out
    if not isinstance(raw, list):
        warnings.append(f"{source}: subscribe/notify must be a list")
        return out
    for item in raw:
        if not isinstance(item, dict) or not str(item.get("channel") or "").strip():
            warnings.append(f"{source}: subscription needs a 'channel': {item!r}")
            continue
        mask = item.get("mask", [])
        if isinstance(mask, str):
            mask = [mask]
        sev = str(item.get("min_severity") or "info")
        if sev not in _SEV_RANK:
            warnings.append(f"{source}: min_severity must be one of {SEVERITIES}, got {sev!r}")
            sev = "info"
        out.append(Sub(str(item["channel"]).strip(), tuple(str(m) for m in (mask or [])), sev, source))
    return out


# --------------------------------------------------------------------------------------- config layers

_YAML_CACHE: dict[str, tuple[tuple[int, int], Any]] = {}


def _load_yaml(path: Path) -> Any:
    import yaml

    try:
        st = path.stat()
        mtime = (st.st_mtime_ns, st.st_size)  # F-334: a float mtime misses two writes inside the FS timestamp tick
    except OSError:
        return {}
    key = str(path)
    hit = _YAML_CACHE.get(key)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        # F-399: a typo used to be cached as {} - every subscription and operator channel silently vanished.
        # Keep the last good parse and say why (once per file version).
        data = hit[1] if hit else {}
        log.warning(
            "%s could not be parsed (%s); %s", path.name, exc, "keeping the last good version" if hit else "ignored"
        )
    put_bounded(_YAML_CACHE, key, (mtime, data), maxsize=bounds_maxsize("tqdaemon.messages", "_YAML_CACHE"))
    return data


def operator_config_path(home: Path) -> Path:
    return Path(home) / "messaging.yaml"


def _section(data: Any) -> dict[str, Any]:
    """The ``messages:`` mapping of a config document (or the document itself when it has no wrapper)."""
    if not isinstance(data, dict):
        return {}
    inner = data.get("messages", data if "channels" in data or "subscribe" in data else {})
    return inner if isinstance(inner, dict) else {}


def _registry_entry(home: Path, project: str) -> dict[str, Any]:
    from tqdaemon.config import registry_path

    data = _load_yaml(registry_path(home))
    entry = ((data or {}).get("projects") or {}).get(project) if isinstance(data, dict) else None
    return entry if isinstance(entry, dict) else {}


def _duration_sec(value: Any, default: float) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", str(value or ""))
    if not m:
        return default
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


@dataclass
class Effective:
    """The merged configuration for one project (and optionally one task)."""

    project: str
    root: Path | None
    channels: dict[str, dict[str, Any]] = field(default_factory=dict)
    subs: dict[str, Sub] = field(default_factory=dict)
    limits: dict[str, Any] = field(default_factory=dict)
    origin: dict[str, str] = field(default_factory=dict)  # channel -> layer that defined it
    warnings: list[str] = field(default_factory=list)

    def routes_for(self, kind: str, severity: str) -> list[str]:
        """Channel names that should receive this message (mask match; ``*`` subscription = all channels off)."""
        silenced = any(s.channel == "*" for s in self.subs.values())
        out = []
        for name, sub in self.subs.items():
            if name == "*" or name not in self.channels:
                continue
            if silenced and self.channels[name]["type"] not in ("ui", "mcp"):
                continue
            if mask_matches(sub.mask, kind, severity, sub.min_severity):
                out.append(name)
        return out


def _ctx(home: Path, project: str, root: Path | None) -> dict[str, str]:
    return {"project": project, "root": str(root or ""), "home": str(home), "date": date.today().isoformat()}


def expand_path(template: str, home: Path, project: str, root: Path | None, **extra: str) -> Path:
    """Expand ``{project} {root} {home} {date}`` (+ ``extra``) in a path template. Raises ValueError."""
    ctx = {**_ctx(home, project, root), **extra}
    try:
        return Path(template.format_map(ctx))
    except (KeyError, IndexError, ValueError) as exc:
        raise ValueError(f"bad path template {template!r}: {exc}") from exc


def _inside(path: Path, *bases: Path | None) -> bool:
    try:
        rp = path.resolve()
    except OSError:
        return False
    for base in bases:
        if base is None:
            continue
        try:
            if rp.is_relative_to(base.resolve()):
                return True
        except OSError:
            continue
    return False


def validate_channel(
    name: str,
    cfg: Any,
    *,
    trusted: bool,
    home: Path,
    project: str,
    root: Path | None,
    allow_remote: bool,
) -> tuple[dict[str, Any] | None, str | None]:
    """Normalise one channel definition. Returns ``(clean, None)`` or ``(None, reason)``."""
    if not _NAME_RE.match(name):
        return None, f"channel name {name!r} is not [A-Za-z0-9_.-]"
    if not isinstance(cfg, dict):
        return None, f"channel {name}: must be a mapping"
    ctype = str(cfg.get("type") or "").strip()
    if ctype not in CHANNEL_TYPES:
        return None, f"channel {name}: type must be one of {CHANNEL_TYPES}, got {ctype!r}"
    if not trusted and ctype not in PROJECT_SAFE_TYPES:
        return (
            None,
            f"channel {name}: type {ctype!r} may only be defined by the operator (messaging.yaml / projects.yaml)",
        )
    clean: dict[str, Any] = {"type": ctype}
    if ctype == "dir":
        path = str(cfg.get("path") or "").strip()
        if not path:
            return None, f"channel {name}: dir channel needs 'path'"
        try:
            sample = expand_path(path, home, project, root)
        except ValueError as exc:
            return None, f"channel {name}: {exc}"
        if not trusted and not _inside(sample, root, home):
            return None, f"channel {name}: path {sample} is outside the project root (operator-only)"
        fmt = str(cfg.get("format") or "markdown-fm")
        if fmt not in DIR_FORMATS:
            return None, f"channel {name}: format must be one of {DIR_FORMATS}"
        clean.update(path=path, format=fmt)
        for key in ("domain", "to", "from", "priority", "create"):
            if key in cfg:
                clean[key] = cfg[key]
    elif ctype == "jsonl":
        clean["path"] = str(cfg.get("path") or "{root}/.tqdaemon/messages.jsonl")
        try:
            sample = expand_path(clean["path"], home, project, root)
        except ValueError as exc:
            return None, f"channel {name}: {exc}"
        if not trusted and not _inside(sample, root, home):
            return None, f"channel {name}: path {sample} is outside the project root (operator-only)"
    elif ctype == "webhook" and str(cfg.get("format") or "") == "telegram":
        token_env, chat_id = str(cfg.get("token_env") or ""), str(cfg.get("chat_id") or "")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env) or not chat_id:
            return None, f"channel {name}: format telegram needs 'token_env' (env var with the bot token) and 'chat_id'"
        if not (allow_remote or trusted):
            return None, f"channel {name}: telegram posts to api.telegram.org, a remote host (operator-only)"
        clean.update(format="telegram", chat_id=chat_id, token_env=token_env, url=TELEGRAM_URL.format(name=token_env))
    elif ctype == "webhook":
        from tqdaemon.notify import validate_notify_url

        try:
            clean["url"] = validate_notify_url(str(cfg.get("url") or ""), allow_remote=allow_remote or trusted)
        except ValueError as exc:
            return None, f"channel {name}: {exc}"
        fmt = str(cfg.get("format") or "generic")
        if fmt not in WEBHOOK_FORMATS:
            return None, f"channel {name}: format must be one of {WEBHOOK_FORMATS}"
        clean["format"] = fmt
        if fmt == "ntfy":
            # ntfy's JSON publishing posts to the server root and names the topic in the body.
            base, _, topic = clean["url"].split("?")[0].rstrip("/").rpartition("/")
            if not topic or base.endswith("/"):
                return None, f"channel {name}: format ntfy needs a topic URL, e.g. https://ntfy.sh/my-topic"
            clean.update(url=base + "/", topic=topic)
        if cfg.get("secret_env"):
            clean["secret_env"] = str(cfg["secret_env"])
    elif ctype == "command":
        argv = cfg.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            return None, f"channel {name}: command channel needs 'argv' (list of strings)"
        clean.update(argv=list(argv), timeout_sec=float(cfg.get("timeout_sec") or 10))
    return clean, None


def _apply_layer(
    eff: Effective,
    layer: dict[str, Any],
    source: str,
    *,
    trusted: bool,
    home: Path,
    allow_remote: bool,
    locked: set[str],
) -> None:
    for name, raw in (layer.get("channels") or {}).items():
        if not trusted and str(name) in locked:
            eff.warnings.append(
                f"{source}: channel {name!r} is defined by the operator; ignoring the project definition"
            )
            continue
        clean, why = validate_channel(
            str(name), raw, trusted=trusted, home=home, project=eff.project, root=eff.root, allow_remote=allow_remote
        )
        if clean is None:
            eff.warnings.append(f"{source}: {why}")
            continue
        eff.channels[str(name)] = clean
        eff.origin[str(name)] = source
        if trusted:
            locked.add(str(name))
    subscribe = layer.get("subscribe")
    if subscribe is None and isinstance(layer.get("defaults"), dict):
        subscribe = layer["defaults"].get("subscribe")
    for sub in _parse_subs(subscribe, source, eff.warnings):
        if sub.channel != "*" and sub.channel not in eff.channels:
            eff.warnings.append(f"{source}: subscription to unknown channel {sub.channel!r}")
            continue
        eff.subs[sub.channel] = sub
    if isinstance(layer.get("limits"), dict):
        eff.limits.update(layer["limits"])


def resolve(
    home: Path, project: str, *, task_notify: Any = None, allow_remote: bool = False, trust_project: bool | None = None
) -> Effective:
    """Merge the layers for ``project``; ``task_notify`` is the task's parsed ``notify:`` value (list / False)."""
    home = Path(home)
    reg = _registry_entry(home, project)
    root = Path(str(reg["root"])) if reg.get("root") else None
    eff = Effective(project=project, root=root)
    eff.channels = {"ui": {"type": "ui"}, "mcp": {"type": "mcp"}}
    eff.origin = {"ui": "built-in", "mcp": "built-in"}
    for ch in ("ui", "mcp"):
        eff.subs[ch] = Sub(ch, DEFAULT_MASK, "info", "built-in")
    locked: set[str] = set()
    operator = _section(_load_yaml(operator_config_path(home)))
    trust = bool(operator.get("trust_project_files")) if trust_project is None else trust_project
    _apply_layer(eff, operator, "messaging.yaml", trusted=True, home=home, allow_remote=allow_remote, locked=locked)
    per_project = (operator.get("projects") or {}).get(project)
    if isinstance(per_project, dict):  # written by `tq messages subscribe` / the Subscriptions panel
        _apply_layer(
            eff,
            per_project,
            "messaging.yaml:projects",
            trusted=True,
            home=home,
            allow_remote=allow_remote,
            locked=locked,
        )
    _apply_layer(eff, _section(reg), "projects.yaml", trusted=True, home=home, allow_remote=allow_remote, locked=locked)
    if root is not None:
        from tqdaemon.config import project_config_path

        proj = _section(_load_yaml(project_config_path(root)))
        _apply_layer(
            eff, proj, ".tqdaemon/project.yaml", trusted=trust, home=home, allow_remote=allow_remote, locked=locked
        )
    for sub in _parse_subs(task_notify, "task notify:", eff.warnings):
        if sub.channel != "*" and sub.channel not in eff.channels:
            eff.warnings.append(f"task notify: unknown channel {sub.channel!r}")
            continue
        eff.subs[sub.channel] = sub
    return eff


# ---------------------------------------------------------------------------------------------- store


def _now() -> str:
    """F-336: same ISO format as every other table (``+00:00``, microseconds): string comparisons across
    tables (runs.finished_at vs messages.ts) are only right when the formats match."""
    return datetime.now(UTC).isoformat()


def _slug(text: str, limit: int = 48) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit] or "message"


def _row_to_dict(row: Any) -> dict[str, Any]:
    d = {k: row[k] for k in row.keys()}
    for key in ("refs", "channels", "deliveries", "data"):
        try:
            d[key] = json.loads(d.get(key) or "null")
        except ValueError:
            d[key] = None
    d["needs_reply"] = bool(d.get("needs_reply"))
    return d


def list_messages(
    conn: Any,
    *,
    project: str | None = None,
    channel: str | None = None,
    since_id: int = 0,
    include_acked: bool = True,
    kinds: list[str] | None = None,
    limit: int = 100,
    newest: bool = False,
    min_severity: str = "info",
) -> list[dict[str, Any]]:
    """Newest-last messages with ``id > since_id`` (the cursor the ``mcp`` channel uses).

    ``kinds`` is a mask (groups, kinds, globs, negation). F-332: it is applied while paging, so ``limit`` counts
    MATCHING messages; filtering after the LIMIT returned empty pages even when matches existed further back,
    and made the MCP drain cursor skip them.
    """
    want = max(1, min(int(limit), 500))
    where = " WHERE 1 = 1"
    base: list[Any] = []
    if project:
        where += " AND project = ?"
        base.append(project)
    if channel:
        esc = channel.replace("!", "!!").replace("%", "!%").replace("_", "!_")  # F-332: literal match, `!` escapes
        where += " AND channels LIKE ? ESCAPE '!'"
        base.append(f'%"{esc}"%')
    if not include_acked:
        where += " AND acked_at IS NULL"
    if min_severity != "info":
        where += " AND severity != 'info'" if min_severity == "warn" else " AND severity = 'action'"
    out: list[dict[str, Any]] = []
    cursor = 0 if newest else int(since_id or 0)
    chunk = want if not kinds else 500
    while len(out) < want:
        if newest:
            sql = f"SELECT * FROM messages{where} AND id > ?"  # noqa: S608 - fixed fragments, values bound
            args = [*base, int(since_id or 0)]
            if cursor:
                sql += " AND id < ?"
                args.append(cursor)
            sql += " ORDER BY id DESC LIMIT ?"
        else:
            sql = f"SELECT * FROM messages{where} AND id > ? ORDER BY id ASC LIMIT ?"  # noqa: S608
            args = [*base, cursor]
        args.append(chunk)
        batch = [_row_to_dict(r) for r in conn.execute(sql, args).fetchall()]
        if not batch:
            break
        for r in batch:
            if not kinds or mask_matches(kinds, r["kind"], r["severity"]):
                out.append(r)
                if len(out) >= want:
                    break
        cursor = batch[-1]["id"]
        if len(batch) < chunk:
            break
    if newest:
        out.reverse()
    return out


def prune_messages(conn: Any, *, per_project: int = 500) -> int:
    """F-333: keep each project's newest ``per_project`` messages, plus every unacknowledged ``action`` message.

    This ran on every insert with a GLOBAL id cutoff, so one chatty project pushed other projects' open `action`
    messages out of the table. Run it from the hourly maintenance instead.
    """
    cur = conn.execute(
        "DELETE FROM messages WHERE id IN ("
        " SELECT id FROM (SELECT id, severity, acked_at,"
        "  ROW_NUMBER() OVER (PARTITION BY project ORDER BY id DESC) AS rn FROM messages)"
        " WHERE rn > ? AND NOT (severity = 'action' AND acked_at IS NULL))",
        (int(per_project),),
    )
    conn.commit()
    return cur.rowcount or 0


INFO_OPEN_DAYS = 3


def close_stale(conn: Any, home: Path | None = None) -> int:
    """Close open messages nobody has to act on any more; returns how many.

    - ``info`` messages older than ``INFO_OPEN_DAYS`` days;
    - a task's problem when a newer run of that task has started since;
    - a YAML problem when the file was changed or removed since (a problem that is still there is reported again).
    """
    now = datetime.now(UTC)
    cutoff = (now - timedelta(days=INFO_OPEN_DAYS)).isoformat()
    closed = [
        int(r[0])
        for r in conn.execute(
            "SELECT id FROM messages WHERE acked_at IS NULL AND severity = 'info' AND last_ts < ?", (cutoff,)
        )
    ]
    closed += [
        int(r[0])
        for r in conn.execute(
            "SELECT m.id FROM messages m WHERE m.acked_at IS NULL AND m.severity != 'info' AND m.kind LIKE 'task.%'"
            " AND m.task_id IS NOT NULL AND EXISTS (SELECT 1 FROM runs r WHERE r.project = m.project"
            " AND r.task_id = m.task_id AND r.run_id > COALESCE(m.run_id, 0) AND r.started_at > m.last_ts)"
        )
    ]
    if home is not None:
        projects = load_projects(home)
        for r in conn.execute(
            "SELECT id, project, last_ts, refs FROM messages WHERE acked_at IS NULL"
            " AND kind IN ('spec.invalid', 'spec.warning')"
        ).fetchall():
            proj, refs, said = projects.get(r["project"]), json_list(r["refs"]), parse_iso(r["last_ts"])
            if proj is None or not refs or said is None:
                continue
            try:
                changed = (proj.queue_dir / str(refs[0])).stat().st_mtime
            except FileNotFoundError:
                closed.append(int(r["id"]))
                continue
            except OSError:
                continue
            if changed > said.timestamp():
                closed.append(int(r["id"]))
    conn.executemany(
        "UPDATE messages SET acked_at = ? WHERE id = ? AND acked_at IS NULL", [(now.isoformat(), i) for i in closed]
    )
    conn.commit()
    return len(closed)


def count_open(conn: Any) -> int:
    """Open messages a person has to act on (severity ``action``): the Messages tab badge (0 when unavailable)."""
    try:
        return int(
            conn.execute("SELECT COUNT(*) FROM messages WHERE acked_at IS NULL AND severity = 'action'").fetchone()[0]
        )
    except sqlite3.Error:
        return 0


def ack_all(conn: Any, project: str | None = None, kind: str | None = None) -> int:
    """Acknowledge every open message (of ``project`` and ``kind`` when given). Returns how many were closed."""
    sql, args = "UPDATE messages SET acked_at = ? WHERE acked_at IS NULL", [_now()]
    for col, value in (("project", project), ("kind", kind)):
        if value:
            sql += f" AND {col} = ?"
            args.append(value)
    cur = conn.execute(sql, args)
    conn.commit()
    return int(cur.rowcount or 0)


def ack_message(conn: Any, message_id: int) -> bool:
    cur = conn.execute("UPDATE messages SET acked_at = ? WHERE id = ? AND acked_at IS NULL", (_now(), int(message_id)))
    conn.commit()
    return cur.rowcount > 0


def drain_messages(
    home: Path, *, project: str | None = None, since_id: int = 0, wait_sec: float = 0.0, channel: str = "mcp"
) -> dict[str, Any]:
    """MCP pull: messages routed to ``channel`` after ``since_id``; long-polls up to ``wait_sec`` (cap 100)."""
    import time

    from tqdaemon import config as cfgmod
    from tqdaemon.db import open_ro

    deadline = time.monotonic() + min(max(float(wait_sec or 0), 0.0), 100.0)
    path = cfgmod.db_path(Path(home))
    conn = None  # F-405: one read-only connection per long-poll (was a new one every 0.5 s for up to 100 s)
    try:
        while True:
            items: list[dict[str, Any]] = []
            if conn is None and path.is_file():
                conn = open_ro(path, timeout=2.0)
            if conn is not None:
                items = list_messages(conn, project=project, channel=channel, since_id=since_id, include_acked=False)
            if items or time.monotonic() >= deadline:
                last = items[-1]["id"] if items else int(since_id or 0)
                return {"messages": items, "count": len(items), "last_id": last}
            time.sleep(0.5)
    finally:
        if conn is not None:
            conn.close()


# ------------------------------------------------------------------------------------------ rendering


_PLAIN_RE = re.compile(r"^[A-Za-z0-9_./@-][A-Za-z0-9_./@ -]*$")


def _yaml_scalar(value: str) -> str:
    """A front-matter value that always parses back to the same string (JSON strings are valid YAML)."""
    return value if _PLAIN_RE.match(value) and not value.endswith(" ") else json.dumps(value, ensure_ascii=False)


def render_markdown(msg: dict[str, Any], *, to: str, priority: str, sender: str, domain: str | None = None) -> str:
    """House-inbox file: front matter + short body. ``trust: system-generated`` marks it as data, not instructions."""
    summary = " ".join(str(msg["title"]).split())[:100]
    lines = [
        "---",
        f"from: {_yaml_scalar(sender)}",
        f"to: {_yaml_scalar(to)}",
        f"type: {'request' if msg.get('needs_reply') else 'info'}",
        f"priority: {priority}",
        f"summary: {_yaml_scalar(summary)}",
        f"kind: {msg['kind']}",
        f"severity: {msg['severity']}",
        f"message_id: tq-{msg['id']}",
        "trust: system-generated",
    ]
    if domain:
        lines.append(f"domain: {_yaml_scalar(domain)}")
    refs = msg.get("refs") or []
    if refs:
        lines.append("refs: " + _yaml_scalar(", ".join(str(r) for r in refs)))
    lines += ["---", f"## {msg['title']}", ""]
    if msg.get("summary"):
        lines += [str(msg["summary"]), ""]
    if msg.get("body"):
        lines += [str(msg["body"])[:_MAX_BODY], ""]
    return "\n".join(lines)


def _webhook_payload(msg: dict[str, Any], fmt: str, ch: dict[str, Any] | None = None) -> dict[str, Any]:
    text = f"[{msg['severity']}] {msg['project']}: {msg['title']}" + (
        f" — {msg['summary']}" if msg.get("summary") else ""
    )
    if fmt == "slack":
        return {"text": text}
    if fmt == "discord":
        return {"content": text[:1900]}
    if fmt == "ntfy":
        priority = {"warn": 4, "action": 5}.get(str(msg["severity"]), 3)
        return {"topic": (ch or {}).get("topic", ""), "message": text[:4000], "priority": priority}
    if fmt == "telegram":
        return {"chat_id": (ch or {}).get("chat_id", ""), "text": text[:4000], "disable_web_page_preview": True}
    return {"schema": "tqdaemon.message/1", **{k: msg.get(k) for k in _PUBLIC_FIELDS}}


_PUBLIC_FIELDS = (
    "id", "ts", "kind", "severity", "project", "task_id", "run_id", "title", "summary", "body", "refs",
    "needs_reply", "count",
)  # fmt: skip


# ----------------------------------------------------------------------------------------- delivery


def _deliver_dir(home: Path, eff: Effective, ch: dict[str, Any], msg: dict[str, Any]) -> str:
    base = expand_path(str(ch["path"]), home, msg["project"], eff.root)
    trusted_origin = eff.origin.get(str(ch.get("_name")), "") in (
        "messaging.yaml",
        "messaging.yaml:projects",
        "projects.yaml",
    )
    create = ch.get("create")
    if create is None:
        create = _inside(base, eff.root, home)
    if not base.is_dir():
        if not create:
            return f"skipped: mailbox {base} does not exist"
        base.mkdir(parents=True, exist_ok=True)
    elif not trusted_origin and not _inside(base, eff.root, home):
        return "skipped: path escapes the project root"
    prio_map = {**PRIORITY_DEFAULT, **(ch.get("priority") or {})}
    priority = str(prio_map.get(msg["severity"], "P3"))
    ext = "json" if ch["format"] == "json" else "md"
    stem = f"{date.today().isoformat()}_{priority}_from-tqdaemon_{_slug(msg['kind'] + '-' + ((msg.get('data') or {}).get('slug') or msg.get('task_id') or msg['project']))}"
    if ch["format"] == "json":
        content = json.dumps({"schema": "tqdaemon.message/1", **{k: msg.get(k) for k in _PUBLIC_FIELDS}}, indent=2)
    else:
        content = render_markdown(
            msg, to=str(ch.get("to") or msg["project"]), priority=priority, sender=str(ch.get("from") or "tqdaemon"),
            domain=str(ch["domain"]) if ch.get("domain") else None,
        )  # fmt: skip
    tmp = base / f".tq-{os.getpid()}-{msg['id']}.tmp"
    tmp.write_text(content + "\n", encoding="utf-8", newline="\n")
    for n in range(1, 200):
        final = base / (f"{stem}.{ext}" if n == 1 else f"{stem}-{n}.{ext}")
        try:
            os.link(tmp, final)
        except FileExistsError:
            continue
        except OSError:  # filesystem without hard links
            if final.exists():
                continue
            os.replace(tmp, final)
            return f"written: {final}"
        tmp.unlink(missing_ok=True)
        return f"written: {final}"
    tmp.unlink(missing_ok=True)
    return "failed: could not find a free file name"


def _deliver_jsonl(home: Path, eff: Effective, ch: dict[str, Any], msg: dict[str, Any]) -> str:
    path = expand_path(str(ch["path"]), home, msg["project"], eff.root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({k: msg.get(k) for k in _PUBLIC_FIELDS}, default=str) + "\n")
    return f"written: {path}"


def _deliver_webhook(home: Path, ch: dict[str, Any], msg: dict[str, Any], allow_remote: bool) -> str:
    from tqdaemon import notify

    payload = _webhook_payload(msg, str(ch.get("format", "generic")), ch)
    headers: dict[str, str] | None = None
    secret = os.environ.get(str(ch.get("secret_env") or ""), "") if ch.get("secret_env") else ""
    if secret:
        digest = hmac.new(secret.encode(), json.dumps(payload, default=str).encode(), hashlib.sha256).hexdigest()
        headers = {"X-TQ-Signature": f"sha256={digest}"}
    notify._ensure_webhook_worker()
    try:
        notify._WEBHOOK_QUEUE.put_nowait((ch["url"], payload, home, allow_remote, headers))
    except Exception:  # noqa: BLE001 - queue.Full or anything else: dead-letter instead of dropping
        notify.record_dead_letter(home, ch["url"], payload, "webhook queue full", 0)
        return "queued-failed: dead-lettered"
    return "queued"


def _deliver_command(ch: dict[str, Any], msg: dict[str, Any]) -> str:
    body = json.dumps({"schema": "tqdaemon.message/1", **{k: msg.get(k) for k in _PUBLIC_FIELDS}}, default=str)

    def run() -> None:
        try:
            subprocess.run(  # noqa: S603 - argv comes from the operator's own config
                ch["argv"], input=body, text=True, timeout=ch["timeout_sec"], capture_output=True, check=False
            )
        except (OSError, subprocess.SubprocessError):
            log.warning("message command channel failed: %s", ch["argv"][:1], exc_info=True)

    # F-405: a bounded pool - each delivery used to start its own thread, with no limit.
    try:
        _command_pool().submit(run)
    except RuntimeError:  # interpreter shutting down
        return "skipped: shutting down"
    return "started"


@functools.cache
def _command_pool() -> Any:
    from concurrent.futures import ThreadPoolExecutor

    return ThreadPoolExecutor(max_workers=4, thread_name_prefix="tq-message-command")


def _push(home: Path, eff: Effective, name: str, msg: dict[str, Any], allow_remote: bool) -> str:
    ch = dict(eff.channels[name], _name=name)
    kind = ch["type"]
    try:
        if kind == "dir":
            return _deliver_dir(home, eff, ch, msg)
        if kind == "jsonl":
            return _deliver_jsonl(home, eff, ch, msg)
        if kind == "webhook":
            return _deliver_webhook(home, ch, msg, allow_remote)
        if kind == "command":
            return _deliver_command(ch, msg)
        if kind == "toast":
            from tqdaemon.notify import _send_toast, task_toast_key

            level = {"action": "red", "warn": "amber"}.get(msg["severity"], "green")
            key = (
                task_toast_key(
                    msg["project"],
                    msg["task_id"],
                    msg.get("run_id"),
                    "started" if msg["kind"] == "task.started" else "ended",
                )
                if msg.get("task_id") and msg.get("run_id")
                else None
            )
            _send_toast(
                f"tq: {msg['title']}",
                f"{msg['project']}: {msg.get('summary') or msg['kind']}",
                level=level,
                dedupe_key=key,
            )
            return "shown"
        if kind == "stdout":
            print(f"[messages] {msg['severity']} {msg['project']} {msg['kind']}: {msg['title']}", flush=True)
            return "printed"
        return "stored"  # ui / mcp: the messages table is the channel
    except Exception as exc:  # noqa: BLE001 - one channel failing must not affect the others or the scheduler
        log.warning("message channel %s failed: %s", name, exc)
        return f"failed: {exc}"[:300]


# ------------------------------------------------------------------------------------------- emitting


_TLS = threading.local()


def _thread_conn(path: Path, opener: Any) -> Any:
    """One write connection per thread and DB path: emit runs from the tick, runner threads and HTTP handlers, and
    opening a connection per event added lock contention on the shared queue.db."""
    cached = getattr(_TLS, "conn", None)
    if cached is not None and cached[0] == str(path):
        return cached[1]
    _drop_thread_conn()
    conn = opener(path, timeout=5.0, check_same_thread=False)
    _TLS.conn = (str(path), conn)
    return conn


def _drop_thread_conn() -> None:
    cached = getattr(_TLS, "conn", None)
    _TLS.conn = None
    if cached is not None:
        try:
            cached[1].close()
        except Exception:
            log.debug("closing message connection failed", exc_info=True)


def _task_notify(conn: Any, project: str, task_id: str | None) -> Any:
    if not task_id:
        return None
    try:
        row = conn.execute("SELECT notify FROM tasks WHERE project = ? AND task_id = ?", (project, task_id)).fetchone()
    except Exception:  # noqa: BLE001 - old DB without the column: no per-task override
        return None
    if row is None or not row[0]:
        return None
    try:
        val = json.loads(row[0])
    except ValueError:
        return None
    return False if val is False else (val or None)


def emit(
    home: Path,
    kind: str,
    project: str,
    *,
    task_id: str | None = None,
    run_id: int | None = None,
    severity: str | None = None,
    title: str | None = None,
    summary: str = "",
    body: str = "",
    refs: tuple[str, ...] | list[str] = (),
    dedupe_key: str | None = None,
    needs_reply: bool = False,
    data: dict[str, Any] | None = None,
    conn: Any = None,
    only_channels: list[str] | None = None,
) -> dict[str, Any] | None:
    """Record a message and push it to every channel the project subscribed to. Never raises."""
    try:
        return _emit(
            Path(home), kind, project, task_id, run_id, severity, title, summary, body, list(refs), dedupe_key,
            needs_reply, data, conn, only_channels,
        )  # fmt: skip
    except Exception:
        log.warning("emit %s for %s failed", kind, project, exc_info=True)
        return None


def _emit(
    home: Path,
    kind: str,
    project: str,
    task_id: str | None,
    run_id: int | None,
    severity: str | None,
    title: str | None,
    summary: str,
    body: str,
    refs: list[str],
    dedupe_key: str | None,
    needs_reply: bool,
    data: dict[str, Any] | None,
    conn: Any,
    only_channels: list[str] | None = None,
) -> dict[str, Any] | None:
    from tqdaemon import config as cfgmod
    from tqdaemon.db import get_config, open_write_conn

    info = KINDS.get(kind)
    if info is None:
        log.warning("unknown message kind %r (add it to tqdaemon.messages.KINDS)", kind)
    sev = severity or (info.severity if info else "info")
    borrowed = conn is not None  # F-329: the caller's connection (the tick's) is theirs to close, never ours
    if conn is None:
        path = cfgmod.db_path(home)
        if not path.is_file():
            return None
        conn = _thread_conn(path, open_write_conn)
    outer = False
    try:
        cfg = get_config(conn)
        allow_remote = cfg_bool(cfg, "notify_allow_remote")
        eff = resolve(home, project, task_notify=_task_notify(conn, project, task_id), allow_remote=allow_remote)
        routes = [c for c in only_channels if c in eff.channels] if only_channels else eff.routes_for(kind, sev)
        key = dedupe_key or f"{kind}:{task_id or ''}"
        window = _duration_sec(
            eff.limits.get("dedupe_window"), 7 * 86400.0 if kind_group(kind) == "advice" else 86400.0
        )  # advice repeats after a daemon restart re-parses every YAML
        if kind in _WEEKLY_KINDS:
            window = max(window, 7 * 86400.0)  # script advice: at most weekly per task, whatever the project window
        cutoff = (datetime.now(UTC) - timedelta(seconds=window)).isoformat()
        # F-372: a borrowed connection that is already inside the caller's transaction gets a SAVEPOINT - the
        # emit never commits or rolls back the caller's own pending writes.
        outer = borrowed and conn.in_transaction
        if outer:
            conn.execute("SAVEPOINT tq_emit")
        else:
            # F-330: take the write lock BEFORE the dedupe lookup. Check-then-insert on separate connections let
            # two threads (tick + HTTP) both see "no duplicate" and both insert.
            conn.execute("BEGIN IMMEDIATE")

        def _done() -> None:
            conn.execute("RELEASE tq_emit") if outer else conn.commit()

        dup = conn.execute(
            "SELECT id, count FROM messages WHERE project = ? AND dedupe_key = ? AND last_ts >= ? ORDER BY id DESC LIMIT 1",
            (project, key, cutoff),
        ).fetchone()
        now = _now()
        if dup is not None:
            conn.execute("UPDATE messages SET count = count + 1, last_ts = ? WHERE id = ?", (now, dup["id"]))
            _done()
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (dup["id"],)).fetchone()
            return {**_row_to_dict(row), "deduped": True}
        per_kind = int(eff.limits.get("per_kind_per_day") or 20)
        day = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        recent = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE project = ? AND kind = ? AND ts >= ?", (project, kind, day)
        ).fetchone()[0]
        limited = recent >= per_kind
        cur = conn.execute(
            "INSERT INTO messages (ts, last_ts, kind, severity, project, task_id, run_id, title, summary, body, refs,"
            " dedupe_key, count, needs_reply, channels, deliveries, data) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)",
            (
                now, now, kind, sev, project, task_id, run_id, (title or (info.title if info else kind))[:200],
                summary[:500], body[:_MAX_BODY], json.dumps(list(refs)), key, int(needs_reply), json.dumps(routes),
                "{}", json.dumps(data or {}, default=str),
            ),
        )  # fmt: skip
        mid = int(cur.lastrowid or 0)
        _done()
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
        msg = _row_to_dict(row)
        deliveries: dict[str, str] = {}
        for name in routes:
            deliveries[name] = (
                "rate-limited"
                if limited and eff.channels[name]["type"] not in ("ui", "mcp")
                else (_push(home, eff, name, msg, allow_remote))
            )
        for w in eff.warnings:
            log.debug("messaging config: %s", w)
        conn.execute("UPDATE messages SET deliveries = ? WHERE id = ?", (json.dumps(deliveries), mid))
        if not outer:
            conn.commit()
        msg["deliveries"] = deliveries
        return msg
    except Exception:
        if borrowed:
            # F-372: undo only the emit's own writes; the caller's pending work survives.
            try:
                if outer:
                    conn.execute("ROLLBACK TO tq_emit")
                    conn.execute("RELEASE tq_emit")
                elif conn.in_transaction:
                    conn.rollback()
            except sqlite3.Error:
                pass
        else:
            _drop_thread_conn()  # a handle that failed is not reused (DB replaced/locked); the next event reconnects
        raise


def _open_home_ro(home: Path) -> Any:
    """Read-only connection to the home's queue DB, or None when there is none."""
    from tqdaemon import config as cfgmod
    from tqdaemon.db import open_ro

    path = cfgmod.db_path(Path(home))
    return open_ro(path, timeout=2.0) if path.is_file() else None


#: Runs shorter than this get no advice about progress or restarts: little is at stake.
LONG_RUN_SEC = 1800
_WEEKLY_KINDS = frozenset({"advice.no_progress", "advice.not_restartable"})
_SUSPEND_FIRST_REASONS = frozenset({"wall_clock_cap", "evicted", "over_limit", "scavenger_preempt", "priority_preempt"})
_COOKBOOK = "Cookbook: docs/agents/task-script-cookbook.md in the tqdaemon repository (clients: tq_client)."


def emit_script_advice(home: Path, project: str, task_id: str, run_id: int) -> None:
    """After a long run ends: ask the project for progress reporting and restartable task scripts."""
    conn = _open_home_ro(home)
    if conn is None:
        return
    try:
        run = conn.execute(
            "SELECT exit_code, progress_pct, wall_sec, last_error_code, stopped_by, stop_reason FROM runs "
            "WHERE run_id = ? AND finished_at IS NOT NULL",
            (run_id,),
        ).fetchone()
    finally:
        conn.close()
    if run is None or int(run["wall_sec"] or 0) < LONG_RUN_SEC:
        return
    minutes = int(run["wall_sec"]) // 60
    year, week, _ = datetime.now(UTC).isocalendar()
    this_week = f"{year}-W{week:02d}"  # in the key: repeats refresh a message's age, so a fixed key would never resend
    common: dict[str, Any] = {"task_id": task_id, "run_id": run_id, "refs": [f"run:{run_id}"]}
    if run["progress_pct"] is None:
        emit(
            home,
            "advice.no_progress",
            project,
            title=f"{task_id}: {minutes} min without any progress report",
            summary="nobody could tell how far the run was or when it would end",
            body=f"Report progress from the task script (percent done), so ETA and stall detection work. {_COOKBOOK}",
            dedupe_key=f"advice.no_progress:{task_id}:{this_week}",
            **common,
        )
    # Blame only stops that first asked the task to suspend: an operator stop, the wall-clock cap, a lowered limit, eviction and
    # scavenger preemption. Not hard kills, RAM stops, orphans, host sleep or a plain failure.
    # Exit 75 = cooperative suspend, 0 = finished.
    asked = run["stop_reason"] in _SUSPEND_FIRST_REASONS or (
        run["stopped_by"] == "user" and run["last_error_code"] != tqerr.STOP_KILLED
    )
    if not asked or run["exit_code"] in (None, 0, 75):
        return
    emit(
        home,
        "advice.not_restartable",
        project,
        title=f"{task_id}: {minutes} min of work at risk",
        summary="the run was asked to suspend and did not exit cooperatively (exit 75)",
        body=(
            "Make the script restartable: handle the suspend request and exit 75, checkpoint every ~10 minutes, "
            "and resume from the checkpoint (resume_args in the task YAML, or automatically on re-run). "
            f"If it already resumes on re-run, only the suspend handling is missing. {_COOKBOOK}"
        ),
        dedupe_key=f"advice.not_restartable:{task_id}:{this_week}",
        **common,
    )


def emit_ram_hint_advice(home: Path, project: str, task_id: str) -> None:
    """After a run ends: if the RAM hint for this task discarded an outlier peak, tell the project (once per value)."""
    from tqdaemon.estimate import explain_ram_hint

    conn = _open_home_ro(home)
    if conn is None:
        return
    try:
        row = conn.execute(
            "SELECT resources FROM tasks WHERE project = ? AND task_id = ?", (project, task_id)
        ).fetchone()

        declared = row_resources(row) if row else None
        why = explain_ram_hint(conn, project, task_id, declared)
    finally:
        conn.close()
    declared_ram = float(why.get("declared_ram_gib") or 0.0)
    peaks = sorted(float(p) for p in (why.get("own_peaks_gib") or []) if p)
    if declared_ram >= 2.0 and len(peaks) >= 3:
        median = peaks[len(peaks) // 2]
        if median > 1.5 * declared_ram or median < 0.35 * declared_ram:
            word = "above" if median > declared_ram else "far below"
            emit(
                home,
                "hint.ram_declared_off",
                project,
                task_id=task_id,
                title=f"{task_id}: declared RAM {declared_ram:g} GiB vs typical peak {median:.1f} GiB",
                summary=f"typical peak is {word} the declared value",
                body="Declare resources.ram_gib close to the real peak: too low risks RAM stops, too high blocks other tasks.",
                dedupe_key=f"hint.ram_declared_off:{task_id}:{round(declared_ram)}:{round(median)}",
            )
    dropped = why.get("dropped_outlier")
    if not dropped:
        return
    emit(
        home,
        "hint.ram_outlier",
        project,
        task_id=task_id,
        title=f"{task_id}: one RAM peak ({dropped:.1f} GiB) was ignored",
        summary=f"scheduler hint is now {why['ram_gib']:.1f} GiB (source: {why['source']})",
        body=(
            f"Own peaks (GiB): {', '.join(f'{p:.1f}' for p in why['own_peaks_gib'])}. A peak more than 3x the next "
            "one is treated as a measurement artefact. If it is real, declare resources.ram_gib in the task YAML; "
            "`tq hint show` explains the estimate, `tq hint reset` clears it."
        ),
        dedupe_key=f"hint.ram_outlier:{task_id}:{round(float(dropped), 1)}",
    )


RAM_STOP_ADVICE_RUNS = 3
RAM_STOP_ADVICE_DAYS = 14


def emit_ram_stop_advice(home: Path, project: str, task_id: str) -> None:
    """After a RAM stop: when it keeps happening to this task, say whether its own size is the cause and what to set."""
    from tqdaemon.db import get_config

    conn = _open_home_ro(home)
    if conn is None:
        return
    try:
        since = (datetime.now(UTC) - timedelta(days=RAM_STOP_ADVICE_DAYS)).isoformat()
        rows = conn.execute(
            "SELECT peak_ram_gib, estimated_ram_gib FROM runs WHERE project = ? AND task_id = ? "
            "AND last_error_code = 'tq.stop.ram' AND started_at >= ?",
            (project, task_id, since),
        ).fetchall()
        task = conn.execute(
            "SELECT resources, block_reason FROM tasks WHERE project = ? AND task_id = ?", (project, task_id)
        ).fetchone()
        cfg = get_config(conn)
    finally:
        conn.close()
    if len(rows) < RAM_STOP_ADVICE_RUNS or task is None:
        return

    declared = float(row_resources(task).get("ram_gib") or 0.0)
    peak = max((float(r["peak_ram_gib"] or 0.0) for r in rows), default=0.0)
    if peak > max(declared, 1.0) * 1.2:
        advice = (
            f"It uses up to {peak:.1f} GiB but declares {declared:g}. Set `resources.ram_gib: {peak * 1.1:.0f}` or "
            "`ram_gib: auto`, so it starts only when that much is free."
        )
    else:
        advice = (
            f"Its own use is small (peak {peak:.1f} GiB, declared {declared:g}), so something else filled the memory. "
            "Changing this task will not help: look at what held the memory below, and at tasks that declare too little."
        )
    notes = " ".join(n["text"] + "." for n in limit_notes(cfg) if n["key"] == "ram_limit_pct")
    emit(
        home,
        "hint.ram_stops",
        project,
        task_id=task_id,
        title=f"{task_id}: stopped for host RAM {len(rows)} times in {RAM_STOP_ADVICE_DAYS} days",
        summary=advice[:200],
        body="\n\n".join(x for x in (advice, str(task["block_reason"] or ""), notes) if x),
        dedupe_key=f"hint.ram_stops:{task_id}:{datetime.now(UTC):%G-W%V}",
    )


def check(home: Path, project: str, *, allow_remote: bool = False) -> dict[str, Any]:
    """``tq messages check``: effective channels / subscriptions, which layer set them, warnings, reachability."""
    eff = resolve(home, project, allow_remote=allow_remote)
    report: dict[str, Any] = {"project": project, "root": str(eff.root) if eff.root else None, "channels": {}}
    for name, ch in eff.channels.items():
        entry: dict[str, Any] = {"type": ch["type"], "defined_by": eff.origin.get(name, "?")}
        if ch["type"] == "dir":
            base = expand_path(str(ch["path"]), Path(home), project, eff.root)
            entry["path"] = str(base)
            entry["exists"] = base.is_dir()
        elif ch["type"] == "webhook":
            from tqdaemon.notify import redact_notify_url

            entry["url"] = redact_notify_url(ch["url"])
        sub = eff.subs.get(name)
        entry["mask"] = list(sub.mask) if sub else []
        entry["min_severity"] = sub.min_severity if sub else None
        entry["subscribed_by"] = sub.source if sub else None
        report["channels"][name] = entry
    report["warnings"] = list(eff.warnings)
    report["limits"] = dict(eff.limits)
    return report


# ----------------------------------------------------------------------- helpers for producers / surfaces


def home_of_conn(conn: Any) -> Path | None:
    """The tq home a connection belongs to (its queue.db's folder), so setters that only have a conn can emit."""
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            if row[1] == "main" and row[2]:
                return Path(row[2]).parent
    except Exception:  # noqa: BLE001 - best effort
        return None
    return None


def emit_for_conn(conn: Any, kind: str, project: str, **kw: Any) -> dict[str, Any] | None:
    """``emit`` for code that holds a DB connection but not the home. The connection must not be mid-transaction."""
    home = home_of_conn(conn)
    return emit(home, kind, project, **kw) if home else None


def registered_projects(home: Path) -> list[str]:
    from tqdaemon.config import registry_path

    data = _load_yaml(registry_path(Path(home)))
    projects = (data or {}).get("projects") if isinstance(data, dict) else None
    return sorted(str(p) for p in (projects or {}))


def broadcast(
    home: Path,
    kind: str,
    *,
    title: str,
    summary: str = "",
    body: str = "",
    projects: list[str] | None = None,
    severity: str | None = None,
    needs_reply: bool = False,
) -> list[str]:
    """Send one message to several projects (default: all registered); returns the project names reached."""
    names = projects if projects else registered_projects(home)
    key = f"{kind}:{title}:{date.today().isoformat()}"
    sent = []
    for p in names:
        if emit(
            home, kind, p, title=title, summary=summary, body=body, severity=severity, dedupe_key=key,
            needs_reply=needs_reply,
        ):  # fmt: skip
            sent.append(p)
    return sent


_SUBSCRIPTION_LOCK = threading.Lock()


@contextlib.contextmanager
def _file_lock(path: Path, timeout: float = 10.0):
    """Cross-process lock via an exclusive lock file (stale after 30 s), for read-modify-write of one file."""
    import time

    lock = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 30:
                    lock.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise ValueError(f"{path.name} is being written by another process; retry in a moment") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def rename_project_subscriptions(home: Path, old: str, new: str) -> bool:
    """F-398: after ``tq project rename`` move ``projects.<old>`` in messaging.yaml to ``<new>``.

    Returns True when an entry moved. An existing ``<new>`` entry is kept (never overwritten).
    """
    import yaml

    path = operator_config_path(home)
    if not path.is_file():
        return False
    with _SUBSCRIPTION_LOCK, _file_lock(path):
        text = path.read_text(encoding="utf-8")
        doc = yaml.safe_load(text) or {}
        if not isinstance(doc, dict):
            return False
        sec = doc.get("messages") if isinstance(doc.get("messages"), dict) else doc
        projects = sec.get("projects") if isinstance(sec, dict) else None
        if not isinstance(projects, dict) or old not in projects or new in projects:
            return False
        projects[new] = projects.pop(old)
        header = []
        for line in text.splitlines():
            if line.startswith("#") or not line.strip():
                header.append(line)
            else:
                break
        out = "\n".join(header).rstrip("\n") + ("\n" if header else "") + yaml.safe_dump(doc, sort_keys=False)
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(out)
        os.replace(tmp_name, path)
        _YAML_CACHE.pop(str(path), None)
        return True


def set_subscription(
    home: Path,
    project: str,
    channel: str,
    mask: list[str],
    *,
    min_severity: str = "info",
    channel_def: dict[str, Any] | None = None,
) -> Effective:
    """Persist one subscription (and optionally a channel definition) for ``project`` in the operator's
    ``messaging.yaml`` under ``projects:``. Keeps the file's leading comment block. Raises ValueError.

    F-334: serialised (threads and processes) - two saves at once used to lose one update, and the fixed temp
    name could make ``os.replace`` fail on Windows.
    """
    path = operator_config_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _SUBSCRIPTION_LOCK, _file_lock(path):
        return _set_subscription_locked(
            home, project, channel, mask, min_severity=min_severity, channel_def=channel_def
        )


def _set_subscription_locked(
    home: Path,
    project: str,
    channel: str,
    mask: list[str],
    *,
    min_severity: str = "info",
    channel_def: dict[str, Any] | None = None,
) -> Effective:
    import yaml

    if not _NAME_RE.match(project) or not _NAME_RE.match(channel):
        raise ValueError("project and channel must match [A-Za-z0-9_.-]")
    if min_severity not in _SEV_RANK:
        raise ValueError(f"min_severity must be one of {SEVERITIES}")
    path = operator_config_path(home)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    header = []
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            header.append(line)
        else:
            break
    doc = yaml.safe_load(text) or {}
    if not isinstance(doc, dict):
        raise ValueError("messaging.yaml is not a mapping")
    sec = doc.setdefault("messages", {}) if "messages" in doc or not doc else doc
    entry = sec.setdefault("projects", {}).setdefault(project, {})
    if channel_def is not None:
        entry.setdefault("channels", {})[channel] = channel_def
    subs = [s for s in entry.get("subscribe", []) if s.get("channel") != channel]
    subs.append({"channel": channel, "mask": list(mask), "min_severity": min_severity})
    entry["subscribe"] = subs
    # Validate the result before touching the file.
    tmp_eff = Effective(project=project, root=None)
    tmp_eff.channels = {"ui": {"type": "ui"}, "mcp": {"type": "mcp"}}
    for name, cd in {**(sec.get("channels") or {}), **(entry.get("channels") or {})}.items():
        clean, why = validate_channel(
            str(name), cd, trusted=True, home=Path(home), project=project, root=None, allow_remote=True
        )
        if clean is None:
            raise ValueError(why or "invalid channel")
        tmp_eff.channels[str(name)] = clean
    if channel not in tmp_eff.channels:
        raise ValueError(f"unknown channel {channel!r}: define it first (messaging.yaml channels) or pass channel_def")
    out = "\n".join(header).rstrip("\n") + ("\n" if header else "") + yaml.safe_dump(doc, sort_keys=False)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(out)
    os.replace(tmp_name, path)
    _YAML_CACHE.pop(str(path), None)
    return resolve(home, project)


def atom_feed(items: list[dict[str, Any]], *, title: str, feed_id: str) -> str:
    """Atom 1.0 document for ``list_messages`` rows (newest first)."""
    from xml.sax.saxutils import escape

    updated = items[0]["last_ts"] if items else _now()
    parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        f"<title>{escape(title)}</title>",
        f"<id>{escape(feed_id)}</id>",
        f"<updated>{escape(str(updated))}</updated>",
    ]
    for m in items:
        text = (m.get("summary") or "") + ("\n\n" + m["body"] if m.get("body") else "")
        parts += [
            "<entry>",
            f"<title>{escape('[' + m['severity'] + '] ' + m['title'])}</title>",
            f"<id>{escape(feed_id + '/' + str(m['id']))}</id>",
            f"<updated>{escape(str(m['last_ts']))}</updated>",
            f'<category term="{escape(m["kind"], {chr(34): "&quot;"})}"/>',
            f'<content type="text">{escape(text)}</content>',
            "</entry>",
        ]
    parts.append("</feed>")
    return "\n".join(parts) + "\n"


def reconcile_inbox_acks(conn: Any, *, limit: int = 2000) -> int:
    """Two-way inbox (round-4 open item): an open message whose mailbox file is gone was read and closed by the
    project (house rule: move it to `inbox/_done/<project>/`), so acknowledge it. Returns how many were acked.

    Only messages whose every `dir` delivery file has disappeared are acked; nothing is acked while a file is still
    in the mailbox, and messages without a mailbox delivery are left alone.
    """
    rows = conn.execute(
        "SELECT id, deliveries FROM messages WHERE acked_at IS NULL AND deliveries LIKE '%written: %' "
        "ORDER BY id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    closed: list[int] = []
    for r in rows:
        deliveries = parse_json_obj(r["deliveries"])
        paths = [str(v)[len("written: ") :] for v in deliveries.values() if str(v).startswith("written: ")]
        if paths and not any(Path(p).exists() for p in paths):
            closed.append(int(r["id"]))
    if closed:
        now = _now()
        conn.executemany(
            "UPDATE messages SET acked_at = ? WHERE id = ? AND acked_at IS NULL", [(now, i) for i in closed]
        )
        conn.commit()
    return len(closed)
