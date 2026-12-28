"""Tasks stats, timeline forecast, schedules, alert rules, operator audit, API tokens.

Read models come from tasks/runs. Timeline projects a forward multi-lane Gantt.
Alert evaluation runs at the end of a scheduler tick. Tokens are SHA-256 hashes;
the legacy config auth_token stays a separate admin credential for workers and
the master lease.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from tqdaemon._db_tasks import get_task
from tqdaemon._time import parse_iso as _parse_iso
from tqdaemon.auth import configured_token, secure_equals, token_required
from tqdaemon.cron import cron_matches
from tqdaemon.dt_utils import iso_utc as _iso
from tqdaemon.dt_utils import now_utc as _now
from tqdaemon.dt_utils import parse_utc as _parse_ts
from tqdaemon.dt_utils import within_window
from tqdaemon.gpu_power import run_fields
from tqdaemon.rows import row_get

_TERMINAL = ("completed", "failed", "interrupted", "suspended", "stopped")
ALERT_KINDS = ("run_duration", "failed_count", "queued_depth", "vram_pct")
ALERT_ACTIONS = ("notify", "notify_stop")
# `feed` can read exactly one thing: the Atom message feed (feed readers cannot send an Authorization header, so it is
# the one token that is meant to travel as ?tq_token=). Safe to hand to a reader app.
TOKEN_SCOPES = ("read", "write", "admin", "feed")
FEED_PATH = "/api/messages.atom"
_TOKEN_PREFIX = "tq_live_"  # noqa: S105 - public token prefix, not a secret

# What a `write` token may POST. F-342: one table, consistent by kind - everything an operator does to a task or a
# project's queue (stop/retry/force/start-now/hold/unhold/approve/priority/enable, freeze/pause and their opposites, bulk
# and batch forms, rerun, suite/group retry) is allowed; changing the system itself (config, tokens, relocate,
# rename, YAML editing, workers) is admin-only. `/api/docs` renders this table.
_WRITE_PREFIXES = (
    "/api/leases",
    "/api/messages/",
    "/api/stop/",
    "/api/retry/",
    "/api/force/",
    "/api/start-now/",
    "/api/hold/",
    "/api/unhold/",
    "/api/approve/",
    "/api/enable/",
    "/api/priority/",
    "/api/mark-processed/",
    "/api/project/freeze/",
    "/api/project/unfreeze/",
    "/api/project/pause/",
    "/api/project/resume/",
    "/api/project/stop-all/",
    "/api/project-set/",
    "/api/project-sets/",
    "/api/tasks/bulk",
    "/api/tasks/retry-batch",
    # F-382: the bulk form of per-project freeze/pause/stop-all (each is already write) and alert acks.
    "/api/projects/bulk",
    "/api/project-steer",
    "/api/health/ack",
)
# Dry-run / ticket POSTs that read tokens may use too (they change nothing).
_READ_POST_PATHS = frozenset({"/api/sse-ticket", "/api/validate", "/api/steering/preview"})


_log = logging.getLogger(__name__)


def percentile(sorted_vals: list[float], p: float) -> float | None:
    """Nearest-rank percentile. ``p`` is 0–100. Empty input is None."""
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return float(sorted_vals[0])
    idx = max(0, math.ceil((p / 100.0) * n) - 1)
    return float(sorted_vals[min(idx, n - 1)])


# Unscoped /api/task-stats can scan every terminal run; cap the grouped response.
TASK_STATS_UNSCOPED_LIMIT = 500


def task_stats(
    conn: sqlite3.Connection,
    *,
    project: str | None = None,
    task_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """One row per (project, task_id) from terminal runs with a duration.

    ``mean_sec`` / ``p50_sec`` / ``p95_sec`` use **completed** runs only.
    ``count`` and ``success_rate`` cover all terminal statuses.
    Without ``project`` (and without ``task_id``), results are capped at
    ``TASK_STATS_UNSCOPED_LIMIT`` (most recently finished tasks first).
    """
    sql = (
        "SELECT project, task_id, started_at, finished_at, status FROM runs "
        "WHERE finished_at IS NOT NULL AND started_at IS NOT NULL "
        "AND status IN ('completed','failed','interrupted','suspended','stopped')"
    )
    args: list[Any] = []
    if project:
        sql += " AND project = ?"
        args.append(project)
    if task_id:
        sql += " AND task_id = ?"
        args.append(task_id)
    grouped: dict[tuple[str, str], list[tuple[float, str, str]]] = {}
    for row in conn.execute(sql, tuple(args)).fetchall():
        started = _parse_ts(row["started_at"])
        finished = _parse_ts(row["finished_at"])
        if started is None or finished is None:
            continue
        dur = (finished - started).total_seconds()
        if dur < 0:
            continue
        key = (row["project"] or "", row["task_id"] or "")
        grouped.setdefault(key, []).append((dur, row["finished_at"], row["status"] or ""))
    out: list[dict[str, Any]] = []
    for (proj, tid), samples in grouped.items():
        last_finish = max(samples, key=lambda s: s[1])[1]
        completed_n = sum(1 for s in samples if s[2] == "completed")
        n = len(samples)
        completed_durs = sorted(s[0] for s in samples if s[2] == "completed")
        if completed_durs:
            mean_sec: float | None = round(sum(completed_durs) / len(completed_durs), 1)
            p50_sec: float | None = round(percentile(completed_durs, 50) or 0, 1)
            p95_sec: float | None = round(percentile(completed_durs, 95) or 0, 1)
        else:
            mean_sec = p50_sec = p95_sec = None
        out.append(
            {
                "project": proj,
                "task_id": tid,
                "last_finish": last_finish,
                "mean_sec": mean_sec,
                "p50_sec": p50_sec,
                "p95_sec": p95_sec,
                "count": n,
                "success_rate": round(completed_n / n, 3) if n else 0,
            }
        )
    if not project and not task_id:
        cap = TASK_STATS_UNSCOPED_LIMIT if limit is None else max(0, int(limit))
        out.sort(key=lambda r: r["last_finish"] or "", reverse=True)
        out = out[:cap]
        out.sort(key=lambda r: (r["project"], r["task_id"]))
    else:
        out.sort(key=lambda r: (r["project"], r["task_id"]))
    return out


def timeline(
    conn: sqlite3.Connection,
    *,
    hours: int = 24,
    project: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Forward forecast Gantt: queued/running (+ cron) packed under concurrency limits."""
    from tqdaemon.timeline_forecast import forecast_timeline

    return forecast_timeline(conn, hours=hours, project=project, now=now)


_CRON_FIRE_CACHE: dict[tuple[str, int], tuple[datetime, datetime]] = {}
_CRON_FIRE_CACHE_MAX = 512


def next_cron_fire(expr: str, now: datetime | None = None, *, hours: int = 48) -> datetime | None:
    """First minute in the next ``hours`` that matches ``expr``. None if none.

    A found fire time stays valid for every later ``now`` up to that minute (nothing
    matched in between), so repeated polls reuse it instead of re-scanning minutes.
    """
    if not expr or not str(expr).strip():
        return None
    cursor_base = _now(now)
    cursor = (cursor_base + timedelta(minutes=1)).replace(second=0, microsecond=0)
    key = (str(expr), hours)
    hit = _CRON_FIRE_CACHE.get(key)
    if hit is not None:
        scanned_from, fire = hit
        if scanned_from <= cursor <= fire:
            return fire
    end = cursor_base + timedelta(hours=hours)
    steps = 0
    limit = hours * 60 + 2
    scan = cursor
    while scan <= end and steps < limit:
        try:
            if cron_matches(expr, scan):
                if len(_CRON_FIRE_CACHE) >= _CRON_FIRE_CACHE_MAX:
                    _CRON_FIRE_CACHE.clear()
                _CRON_FIRE_CACHE[key] = (cursor, scan)
                return scan
        except Exception:  # noqa: BLE001 - a bad cron expression never fires
            return None
        scan += timedelta(minutes=1)
        steps += 1
    return None


def schedules(
    conn: sqlite3.Connection, *, project: str | None = None, now: datetime | None = None
) -> list[dict[str, Any]]:
    sql = (
        "SELECT project, task_id, status, enabled, schedule FROM tasks "
        "WHERE schedule IS NOT NULL AND schedule != '' AND schedule != 'null'"
    )
    args: tuple[Any, ...] = ()
    if project:
        sql += " AND project = ?"
        args = (project,)
    out: list[dict[str, Any]] = []
    for row in conn.execute(sql, args).fetchall():
        try:
            sched = json.loads(row["schedule"] or "null")
        except (TypeError, ValueError):
            continue
        if not isinstance(sched, dict):
            continue
        cron_expr = sched.get("cron")
        if not cron_expr:
            continue
        nxt = next_cron_fire(str(cron_expr), now)
        out.append(
            {
                "project": row["project"],
                "task_id": row["task_id"],
                "status": row["status"],
                "enabled": int(row["enabled"] or 0),
                "cron": str(cron_expr),
                "next_fire": _iso(nxt) if nxt else None,
            }
        )
    out.sort(key=lambda r: (r["next_fire"] or "z", r["project"], r["task_id"]))
    return out


def vram_percent(hardware: dict[str, Any] | None) -> float | None:
    if not hardware:
        return None
    if hardware.get("vram_pct") is not None:
        try:
            return float(hardware["vram_pct"])
        except (TypeError, ValueError):
            pass
    gpus = hardware.get("gpus") or []
    used = 0.0
    total = 0.0
    for g in gpus:
        if not isinstance(g, dict):
            continue
        total += float(g.get("vram_gib") or g.get("vram_total_gib") or 0)
        used += float(g.get("vram_used_gib") or 0)
    if total <= 0:
        return None
    return 100.0 * used / total


def _rule_public(row: sqlite3.Row, *, firing: bool) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "threshold": row["threshold"],
        "window_sec": row["window_sec"],
        "project": row["project"],
        "action": row["action"],
        "enabled": int(row["enabled"] or 0),
        "fire_count": int(row["fire_count"] or 0),
        "last_fired_at": row["last_fired_at"],
        "firing": bool(firing),
    }


def rule_is_firing(
    conn: sqlite3.Connection,
    rule: sqlite3.Row | dict[str, Any],
    *,
    now: datetime | None = None,
    hardware: dict[str, Any] | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """Return (condition, offending runs). Offending runs only for run_duration."""
    if not int(rule["enabled"] or 0):
        return False, []
    kind = rule["kind"]
    threshold = float(rule["threshold"])
    window = int(rule["window_sec"] or 0)
    project = (rule["project"] or "").strip() or None
    moment = _now(now)
    if kind == "run_duration":
        sql = (
            "SELECT run_id, project, task_id, started_at FROM runs "
            "WHERE status = 'running' AND finished_at IS NULL AND started_at IS NOT NULL"
        )
        args: list[Any] = []
        if project:
            sql += " AND project = ?"
            args.append(project)
        offenders = []
        for row in conn.execute(sql, args).fetchall():
            started = _parse_ts(row["started_at"])
            if started is None:
                continue
            elapsed = (moment - started).total_seconds()
            if elapsed > threshold:
                offenders.append(
                    {
                        "run_id": row["run_id"],
                        "project": row["project"],
                        "task_id": row["task_id"],
                        "elapsed_sec": round(elapsed, 1),
                    }
                )
        return bool(offenders), offenders
    if kind == "failed_count":
        cutoff = moment - timedelta(seconds=max(window, 0))
        sql = "SELECT finished_at FROM runs WHERE status = 'failed' AND finished_at IS NOT NULL"
        args = []
        if project:
            sql += " AND project = ?"
            args.append(project)
        n = 0
        for row in conn.execute(sql, args).fetchall():
            fin = _parse_ts(row["finished_at"])
            if fin is not None and fin >= cutoff:
                n += 1
        return n > threshold, []
    if kind == "queued_depth":
        sql = "SELECT COUNT(*) AS n FROM tasks WHERE status = 'queued'"
        args = []
        if project:
            sql += " AND project = ?"
            args.append(project)
        n = int(conn.execute(sql, args).fetchone()["n"])
        return n > threshold, []
    if kind == "vram_pct":
        pct = vram_percent(hardware)
        if pct is None:
            return False, []
        return pct > threshold, []
    return False, []


def list_alerts(
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
    hardware: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM alert_rules ORDER BY id").fetchall()
    rules = []
    firing = 0
    for row in rows:
        active, _ = rule_is_firing(conn, row, now=now, hardware=hardware)
        if active:
            firing += 1
        rules.append(_rule_public(row, firing=active))
    return {"rules": rules, "firing_count": firing}


def count_firing_rules(
    conn: sqlite3.Connection,
    hardware: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> int:
    try:
        return int(list_alerts(conn, now=now, hardware=hardware)["firing_count"])
    except sqlite3.OperationalError:
        return 0


def create_alert(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    name = str(data.get("name") or "").strip()
    kind = str(data.get("kind") or "").strip()
    action = str(data.get("action") or "notify").strip()
    if not name:
        raise ValueError("name is required")
    if kind not in ALERT_KINDS:
        raise ValueError(f"kind must be one of {', '.join(ALERT_KINDS)}")
    if action not in ALERT_ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ALERT_ACTIONS)}")
    try:
        threshold = float(data.get("threshold"))
    except (TypeError, ValueError):
        raise ValueError("threshold must be a number") from None
    try:
        window_sec = int(data.get("window_sec") if data.get("window_sec") is not None else 3600)
    except (TypeError, ValueError):
        raise ValueError("window_sec must be an integer") from None
    if window_sec < 0:
        raise ValueError("window_sec must be >= 0")
    project = str(data.get("project") or "").strip() or None
    enabled = 0 if str(data.get("enabled", 1)).strip() in ("0", "false", "no") else 1
    cur = conn.execute(
        "INSERT INTO alert_rules (name, kind, threshold, window_sec, project, action, enabled) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (name, kind, threshold, window_sec, project, action, enabled),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM alert_rules WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _rule_public(row, firing=False)


def update_alert(conn: sqlite3.Connection, rule_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM alert_rules WHERE id = ?", (rule_id,)).fetchone()
    if row is None:
        return None
    fields: dict[str, Any] = {}
    if "name" in data:
        name = str(data.get("name") or "").strip()
        if not name:
            raise ValueError("name is required")
        fields["name"] = name
    if "kind" in data:
        kind = str(data.get("kind") or "").strip()
        if kind not in ALERT_KINDS:
            raise ValueError(f"kind must be one of {', '.join(ALERT_KINDS)}")
        fields["kind"] = kind
    if "action" in data:
        action = str(data.get("action") or "").strip()
        if action not in ALERT_ACTIONS:
            raise ValueError(f"action must be one of {', '.join(ALERT_ACTIONS)}")
        fields["action"] = action
    if "threshold" in data:
        fields["threshold"] = float(data["threshold"])
    if "window_sec" in data:
        window_sec = int(data["window_sec"])
        if window_sec < 0:
            raise ValueError("window_sec must be >= 0")
        fields["window_sec"] = window_sec
    if "project" in data:
        fields["project"] = str(data.get("project") or "").strip() or None
    if "enabled" in data:
        fields["enabled"] = 0 if str(data.get("enabled")).strip().lower() in ("0", "false", "no") else 1
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(
            f"UPDATE alert_rules SET {sets} WHERE id = ?",  # noqa: S608
            (*fields.values(), rule_id),
        )
        conn.commit()
    row = conn.execute("SELECT * FROM alert_rules WHERE id = ?", (rule_id,)).fetchone()
    return _rule_public(row, firing=False)


def delete_alert(conn: sqlite3.Connection, rule_id: int) -> bool:
    cur = conn.execute("DELETE FROM alert_rules WHERE id = ?", (rule_id,))
    conn.commit()
    return cur.rowcount > 0


def evaluate_alerts(
    conn: sqlite3.Connection,
    home: Path | None,
    hardware: dict[str, Any] | None,
    cfg: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> list[int]:
    """Fire enabled rules whose condition is true and whose cooldown has elapsed.

    Returns the ids that fired on this call. ``notify_stop`` stops the offending
    run only for the per-task kind (``run_duration``).
    """
    moment = _now(now)
    try:
        rows = conn.execute("SELECT * FROM alert_rules WHERE enabled = 1").fetchall()
    except sqlite3.OperationalError:
        return []
    fired: list[int] = []
    for rule in rows:
        if within_window(rule["last_fired_at"], int(rule["window_sec"] or 0), moment):
            continue
        active, offenders = rule_is_firing(conn, rule, now=moment, hardware=hardware)
        if not active:
            continue
        conn.execute(
            "UPDATE alert_rules SET fire_count = fire_count + 1, last_fired_at = ? WHERE id = ?",
            (_iso(moment), rule["id"]),
        )
        conn.commit()
        fired.append(int(rule["id"]))
        _emit_alert(home, cfg, rule, offenders)
        if rule["action"] == "notify_stop" and rule["kind"] == "run_duration" and home is not None:
            from tqdaemon._db_tasks import request_stop_with_control

            for off in offenders:
                try:
                    request_stop_with_control(conn, Path(home), off["project"], off["task_id"])
                except Exception:  # noqa: BLE001 - one stop failure must not stop the others
                    _log.debug("stop of an offending task failed", exc_info=True)
    return fired


def _emit_alert(
    home: Path | None, cfg: dict[str, Any] | None, rule: sqlite3.Row, offenders: list[dict[str, Any]]
) -> None:
    if home is None:
        return
    try:
        from tqdaemon.notify import emit_task_notify

        project = (rule["project"] or "") or (offenders[0]["project"] if offenders else "")
        task_id = offenders[0]["task_id"] if offenders else str(rule["name"])
        emit_task_notify(
            Path(home),
            project=project or "alert",
            task_id=task_id,
            status="failed",
            run_id=offenders[0]["run_id"] if offenders else None,
            exit_code=None,
            last_error_code="tq.alert." + str(rule["kind"]),
            notify_url=None,
            started_by="alert",
            cfg=cfg or {"toast_notifications": False},
            description=f"{rule['name']}: {rule['kind']} > {rule['threshold']}",
            stop_reason=f"alert:{rule['kind']}",
        )
    except Exception:  # noqa: BLE001 - alert notification is best-effort
        return


def _redact_detail(detail: str | None) -> str | None:
    if not detail:
        return detail
    return re.sub(r"tq_live_[A-Za-z0-9_\-]+", "tq_live_[redacted]", detail)


def write_audit(
    conn: sqlite3.Connection,
    actor: str,
    action: str,
    project: str | None = None,
    target: str | None = None,
    detail: str | None = None,
) -> None:
    try:
        conn.execute(
            "INSERT INTO operator_audit (ts, actor, action, project, target, detail) VALUES (?, ?, ?, ?, ?, ?)",
            (
                _iso(_now()),
                (actor or "web").strip() or "web",
                action,
                project or None,
                target or None,
                _redact_detail(detail),
            ),
        )
        conn.commit()
    except sqlite3.OperationalError:
        return


def list_audit(
    conn: sqlite3.Connection,
    *,
    limit: int = 200,
    actor: str | None = None,
    action: str | None = None,
    project: str | None = None,
    since: str | None = None,
    until: str | None = None,
    before_id: int | None = None,
    target: str | None = None,
) -> list[dict[str, Any]]:
    """Newest-first audit events. ``since``/``until`` are ISO timestamps (``ts`` is ISO text).

    ``target`` is what the action touched; for task actions it is the task id (pair it with ``project``)."""
    limit = max(1, min(int(limit), 2000))
    where: list[str] = []
    params: list[Any] = []
    for col, val in (("actor", actor), ("action", action), ("project", project), ("target", target)):
        if val:
            where.append(f"{col} = ?")
            params.append(val)
    if since:
        where.append("ts >= ?")
        params.append(since)
    if until:
        where.append("ts <= ?")
        params.append(until)
    if before_id is not None:
        where.append("id < ?")
        params.append(int(before_id))
    sql = "SELECT id, ts, actor, action, project, target, detail FROM operator_audit"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    rows = conn.execute(sql, (*params, limit)).fetchall()
    return [dict(r) for r in rows]


AUDIT_COLUMNS = ("id", "ts", "actor", "action", "project", "target", "detail")


def audit_to_csv(events: list[dict[str, Any]]) -> str:
    import csv
    import io

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(AUDIT_COLUMNS)
    for e in events:
        w.writerow(["" if e.get(c) is None else e.get(c) for c in AUDIT_COLUMNS])
    return buf.getvalue()


def _hash_token(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _clean_projects(projects: Any) -> list[str]:
    if projects is None or projects == "":
        return []
    if isinstance(projects, str):
        projects = [x for x in re.split(r"[,\s]+", projects) if x]
    if not isinstance(projects, (list, tuple)):
        raise ValueError("projects must be a list of project names")
    out: list[str] = []
    for x in projects:
        x = str(x).strip()
        if x and x not in out:
            out.append(x)
    return out


def create_token(
    conn: sqlite3.Connection,
    name: str,
    scope: str,
    projects: Any = None,
    expires_in_days: Any = None,
    *,
    commit: bool = True,
) -> dict[str, Any]:
    name = (name or "").strip()
    allowed = _clean_projects(projects)
    scope = (scope or "").strip()  # F-379: normalise before use (scope=None crashed on .strip())
    if allowed and scope == "admin":
        raise ValueError("admin tokens cannot be limited to projects")
    if not name:
        raise ValueError("name is required")
    if scope not in TOKEN_SCOPES:
        raise ValueError(f"scope must be one of {', '.join(TOKEN_SCOPES)}")
    days = _clean_expiry_days(expires_in_days)
    secret = _TOKEN_PREFIX + secrets.token_urlsafe(24)
    prefix = secret[:16]
    digest = _hash_token(secret)
    now_dt = _now()
    now = _iso(now_dt)
    expires_at = _iso(now_dt + timedelta(days=days)) if days else None
    cur = conn.execute(
        "INSERT INTO api_tokens (name, token_hash, prefix, scope, created_at, projects, expires_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (name, digest, prefix, scope, now, json.dumps(allowed) if allowed else None, expires_at),
    )
    if commit:
        conn.commit()
    return {
        "id": cur.lastrowid,
        "name": name,
        "prefix": prefix,
        "scope": scope,
        "projects": allowed,
        "created_at": now,
        "expires_at": expires_at,
        "token": secret,
    }


def _clean_expiry_days(value: Any) -> int | None:
    """``expires_in_days`` from a request: empty/None = never; otherwise a whole number of days, 1..3650."""
    if value is None or str(value).strip() == "":
        return None
    try:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError  # 1.5 days is not "1 day"
        days = int(value)
    except (TypeError, ValueError):
        raise ValueError("expires_in_days must be a whole number of days") from None
    if not 1 <= days <= 3650:
        raise ValueError("expires_in_days must be between 1 and 3650")
    return days


def rotate_token(conn: sqlite3.Connection, token_id: int) -> dict[str, Any] | None:
    """Replace a token: a new secret with the same name, scope, project list and lifetime; the old one is revoked.

    Returns the new token (secret shown once) or None when the id is unknown, revoked or expired.
    F-379: one transaction; the guarded revoke makes two concurrent rotates yield one live token, and an
    expired token is not revived as a fresh one.
    """
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    row = conn.execute(
        "SELECT name, scope, projects, created_at, expires_at, revoked_at FROM api_tokens WHERE id = ?", (token_id,)
    ).fetchone()
    expired = False
    if row is not None and row["expires_at"]:
        try:
            expired = datetime.fromisoformat(row["expires_at"]) <= _now()
        except ValueError:
            expired = True
    cur = conn.execute(
        "UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (_iso(_now()), token_id)
    )
    if row is None or expired or cur.rowcount != 1:
        conn.rollback()
        return None
    days = None
    if row["expires_at"]:
        try:
            span = datetime.fromisoformat(row["expires_at"]) - datetime.fromisoformat(row["created_at"])
            days = max(1, round(span.total_seconds() / 86400))
        except ValueError:
            days = None
    try:
        fresh = create_token(
            conn, str(row["name"]), str(row["scope"]), _loads_projects(row["projects"]), days, commit=False
        )
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    return fresh


def list_tokens(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, name, prefix, scope, created_at, last_used_at, revoked_at, projects, expires_at "
        "FROM api_tokens ORDER BY id"
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["projects"] = _loads_projects(d.get("projects"))
        out.append(d)
    return out


def _loads_projects(raw: Any) -> list[str]:
    try:
        v = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [str(x) for x in v] if isinstance(v, list) else []


def _parse_token_projects(raw: Any) -> list[str] | None:
    """``api_tokens.projects`` → allowlist; None = unrestricted, unparseable fails closed ([])."""
    if not raw:
        return None
    try:
        v = json.loads(raw)
    except ValueError:
        return []
    return [str(x) for x in v] if isinstance(v, list) and v else []


# Default-deny: a project-scoped token may only call these, and only with ?project= naming
# allowed projects. Every other route (including unscoped lists) is refused.
# `/api/messages` and its Atom feed are project-filtered by `?project=` (first value), so a token limited to a project
# can read that project's own messages (and nothing else); `/api/messages/config` names operator channels: not here.
_PROJECT_SCOPED_GET = ("/api/queue", "/api/history", "/api/audit", "/api/messages", "/api/messages.atom")


def project_scope_allows(projects: list[str], method: str, path: str, query: dict[str, list[str]]) -> bool:
    if method == "POST" and path.rstrip("/") == "/api/sse-ticket":
        return True
    if method not in ("GET", "HEAD"):
        return False
    if (path.rstrip("/") or "/") not in _PROJECT_SCOPED_GET:
        return False
    wanted = [v for v in query.get("project", [])]
    if not wanted or any(v not in projects for v in wanted):
        return False
    # F-376: ?projects= / ?set= win over ?project= in resolve_set_scope, so a scoped token could name
    # its own project and still read others. Every name they add must be in the allowlist too; a set
    # (resolved server-side to arbitrary members) is refused outright for scoped tokens.
    if query.get("set"):
        return False
    for raw in query.get("projects", []):
        if any(p.strip() and p.strip() not in projects for p in raw.split(",")):
            return False
    return True


def revoke_token(conn: sqlite3.Connection, token_id: int) -> bool:
    row = conn.execute("SELECT id, revoked_at FROM api_tokens WHERE id = ?", (token_id,)).fetchone()
    if row is None:
        return False
    if row["revoked_at"]:
        return True
    conn.execute(
        "UPDATE api_tokens SET revoked_at = ? WHERE id = ?",
        (_iso(_now()), token_id),
    )
    conn.commit()
    return True


def resolve_access(
    cfg: dict[str, Any],
    conn: sqlite3.Connection,
    provided: str | None,
) -> tuple[str | None, str | None]:
    """Return (scope, via) or (None, None) when the credential is rejected.

    ``via`` is ``legacy`` for config.auth_token (or auth disabled) and ``token``
    for a non-revoked api_tokens row. Workers must keep using the legacy token.
    """
    scope, via, _projects = resolve_access_with_projects(cfg, conn, provided)
    return scope, via


def resolve_access_with_projects(
    cfg: dict[str, Any],
    conn: sqlite3.Connection,
    provided: str | None,
) -> tuple[str | None, str | None, list[str] | None]:
    """``resolve_access`` plus the token's project allowlist, from one ``api_tokens`` read.

    The allowlist is None for legacy access or an unrestricted token (F-230: the auth
    hot path used to look the same token row up twice per request).
    """
    if not token_required(cfg):
        return "admin", "legacy", None
    expected = configured_token(cfg)
    if provided and secure_equals(provided, expected):
        return "admin", "legacy", None
    if not provided:
        return None, None, None
    digest = _hash_token(provided)
    try:
        row = conn.execute(
            "SELECT id, scope, revoked_at, last_used_at, projects, expires_at FROM api_tokens WHERE token_hash = ?",
            (digest,),
        ).fetchone()
    except sqlite3.OperationalError:
        return None, None, None
    if row is None or row["revoked_at"]:
        return None, None, None
    expires_at = row_get(row, "expires_at")
    if expires_at and str(expires_at) <= _iso(_now()):  # expired: as good as revoked
        return None, None, None
    # Wave C3: throttle last_used_at writes (~1/min) to cut SQLite contention on GETs.
    now = _now()
    try:
        prev = row_get(row, "last_used_at")
    except (KeyError, IndexError, TypeError):
        prev = None
    should_touch = True
    if prev:
        try:
            prev_dt = _parse_iso(str(prev))
            if prev_dt.tzinfo is None:
                prev_dt = prev_dt.replace(tzinfo=UTC)
            should_touch = (now - prev_dt).total_seconds() >= 60.0
        except (TypeError, ValueError):
            should_touch = True
    if should_touch:
        # F-267: never commit on the caller's read TLS conn — open a short write conn.
        db_file = ""
        try:
            db_file = str(conn.execute("PRAGMA database_list").fetchone()[2] or "")
        except (sqlite3.Error, TypeError, IndexError):
            db_file = ""
        if db_file and db_file != ":memory:":
            from tqdaemon.db import open_write_conn

            try:
                w = open_write_conn(db_file, timeout=2.0)
                try:
                    w.execute(
                        "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
                        (_iso(now), row["id"]),
                    )
                    w.commit()
                finally:
                    w.close()
            except sqlite3.Error:
                pass  # touch is best-effort; auth still succeeds
        else:
            try:
                conn.execute(
                    "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
                    (_iso(now), row["id"]),
                )
                conn.commit()
            except sqlite3.Error:
                pass
    return str(row["scope"]), "token", _parse_token_projects(row_get(row, "projects"))


_WORKER_PREFIXES = (
    "/api/worker",
    "/api/transfer/",
    # F-302: project source, packaged overlays, sync manifests/files and run data carry the same `env:`
    # content F-117 hides from scoped tokens; only the master auth_token (workers) may fetch them.
    "/api/bundle/",
    "/api/package/",
    "/api/sync/",
    "/api/data/manifest/",
    "/api/data/file/",
    "/api/data/upload/",
    "/api/data/push/",
    # (F-381, dropped: /api/data/blob/ and /api/data/snapshot/ already require the run's finalize token.)
)


def is_worker_path(path: str) -> bool:
    path = path.rstrip("/") or "/"
    return path == "/api/yield-master" or path.startswith(_WORKER_PREFIXES)


def scope_allows(scope: str | None, method: str, path: str) -> bool:
    if scope == "admin":
        return True
    path = path.rstrip("/") or "/"
    if scope == "feed":
        return method in ("GET", "HEAD") and path == FEED_PATH
    if method == "GET" or method == "HEAD":
        # F-117: raw YAML (may contain env:) is admin-only for scoped tokens.
        if path.startswith("/api/tasks/") and path.endswith(("/yaml", "/yaml-history")):
            return False
        # F-305: the token list (names, prefixes, scopes, project lists) is admin-only.
        if path == "/api/tokens" or path.startswith("/api/tokens/"):
            return False
        # F-388: absolute host paths of every project (F-116 keeps paths away from scoped tokens).
        if path == "/api/project-roots":
            return False
        return scope in ("read", "write")
    if path in _READ_POST_PATHS and method == "POST":
        return scope in ("read", "write")
    if scope != "write":
        return False
    if any(
        path.startswith(prefix.rstrip("/")) and (path == prefix.rstrip("/") or path.startswith(prefix))
        for prefix in _WRITE_PREFIXES
    ):
        return True
    if path.startswith("/api/groups/") and (path.endswith("/stop") or path.endswith("/retry")):
        return True
    if path.startswith("/api/suites/") and path.endswith("/retry"):
        return True
    if path.startswith("/api/runs/") and path.endswith("/rerun"):
        return True
    # F-382: claim (take ownership) and hint-reset are per-task operator actions like retry/priority.
    if path.startswith("/api/tasks/") and path.endswith(("/retry", "/patch", "/priority", "/claim", "/hint-reset")):
        return True
    if path.startswith("/api/project/") and path.endswith("/set"):
        return True
    return False


def pause_task(conn: sqlite3.Connection, project: str, task_id: str) -> tuple[bool, str | None]:
    """Disable a task (schedule pause). Running tasks are refused.

    F-262: when a YAML source exists, the file must be patched successfully before
    the DB row flips — otherwise a cache-hit sync can push ``enabled: true`` back.
    """
    row = get_task(conn, project, task_id)
    if row is None:
        return False, "task not found"
    if row["status"] == "running":
        return False, "cannot pause a running task"
    yaml_path = row["yaml_source"] or ""
    if yaml_path:
        from tqdaemon.yaml_patch import patch_task_yaml

        try:
            patch_task_yaml(Path(yaml_path), {"enabled": False}, task_id=task_id)
        except (OSError, ValueError) as exc:
            return False, f"cannot pause: YAML patch failed: {exc}"
    from tqdaemon.db import _now as _db_now

    # F-370: a claim during the YAML patch keeps its 'running' status (no live process on a
    # 'disabled' row); the task is still disabled for future runs.
    conn.execute(
        "UPDATE tasks SET enabled = 0, "
        "status = CASE WHEN status = 'running' THEN status ELSE 'disabled' END, updated_at = ? "
        "WHERE project = ? AND task_id = ?",
        (_db_now(), project, task_id),
    )
    conn.commit()
    now = conn.execute("SELECT status FROM tasks WHERE project=? AND task_id=?", (project, task_id)).fetchone()
    if now is not None and now["status"] == "running":
        return True, "task started meanwhile; it finishes this run and stays paused afterwards"
    return True, None


_RUN_DIFF_FIELDS = (
    "status",
    "exit_code",
    "wall_sec",
    "worker_id",
    "package_hash",
    "last_error_code",
    "error_category",
    "peak_ram_gib",
    "peak_vram_gib",
    "peak_cpu_pct",
    "spec_command",
)


def _loads(text: str | None, default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except ValueError:
        return default


def run_detail(conn: sqlite3.Connection, run_id: int) -> dict[str, Any] | None:
    """One run with its spec snapshot and parsed metrics; ``None`` if unknown."""
    row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    d = {k: row[k] for k in row.keys() if k not in ("finalize_token", "log_path")}
    d["args"] = _loads(d.pop("args_json", None), None)
    d["env_keys"] = _loads(d.pop("env_keys_json", None), None)
    d["metrics"] = _loads(d.pop("metrics_json", None), {})
    d.update(run_fields(d.pop("gpu_power_json", None)))
    d["anomaly"] = run_anomaly(conn, d)
    return d


ANOMALY_MIN_SAMPLES = 5
ANOMALY_RATIO = 1.5
_ANOMALY_METRICS = (("peak_ram_gib", "ram"), ("peak_vram_gib", "vram"), ("wall_sec", "wall"))


def _anomaly_flags_from_baseline(
    run: dict[str, Any],
    prior: list[Any],
) -> list[dict[str, Any]]:
    """Compare one run against prior completed-run rows (already filtered by run_id)."""
    from tqdaemon.estimate import _p95

    if len(prior) < ANOMALY_MIN_SAMPLES:
        return []
    flags: list[dict[str, Any]] = []
    for col, label in _ANOMALY_METRICS:
        value = run.get(col)
        base = _p95([float(r[col]) for r in prior if r[col] is not None])
        if value is None or base <= 0:
            continue
        ratio = float(value) / base
        if ratio > ANOMALY_RATIO:
            flags.append({"metric": label, "value": value, "baseline_p95": base, "ratio": round(ratio, 2)})
    return flags


def run_anomaly(conn: sqlite3.Connection, run: dict[str, Any]) -> dict[str, Any]:
    """Flag peaks/wall time well above what earlier completed runs of the task used.

    The baseline is the p95 of the last 20 completed runs before this one; with fewer than
    ``ANOMALY_MIN_SAMPLES`` of them nothing is flagged. A metric is flagged when it exceeds
    ``ANOMALY_RATIO`` x baseline.
    """
    rows = conn.execute(
        "SELECT peak_ram_gib, peak_vram_gib, wall_sec FROM runs "
        "WHERE project = ? AND task_id = ? AND run_id < ? AND status = 'completed' "
        "ORDER BY run_id DESC LIMIT 20",
        (run.get("project"), run.get("task_id"), run.get("run_id")),
    ).fetchall()
    return {"samples": len(rows), "flags": _anomaly_flags_from_baseline(run, list(rows))}


def annotate_run_anomalies(conn: sqlite3.Connection, runs: list[dict[str, Any]]) -> None:
    """Batch-attach ``anomalies`` flags for completed runs on a history page.

    One prior-run query per distinct (project, task_id) instead of N+1.
    Mutates ``runs`` in place; skips non-completed rows.
    """
    completed = [r for r in runs if r.get("status") == "completed"]
    if not completed:
        return
    by_task: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in completed:
        key = (str(r.get("project") or ""), str(r.get("task_id") or ""))
        by_task.setdefault(key, []).append(r)
    for (project, task_id), group in by_task.items():
        max_run = max(int(r.get("run_id") or 0) for r in group)
        # Extra headroom so each page run still has up to 20 priors before it.
        fetch_n = 20 + len(group)
        priors = list(
            conn.execute(
                "SELECT run_id, peak_ram_gib, peak_vram_gib, wall_sec FROM runs "
                "WHERE project = ? AND task_id = ? AND run_id < ? AND status = 'completed' "
                "ORDER BY run_id DESC LIMIT ?",
                (project, task_id, max_run, fetch_n),
            ).fetchall()
        )
        for r in group:
            rid = int(r.get("run_id") or 0)
            before = [p for p in priors if int(p["run_id"]) < rid][:20]
            flags = _anomaly_flags_from_baseline(r, before)
            if flags:
                r["anomalies"] = flags


def diff_runs(conn: sqlite3.Connection, a: int, b: int) -> dict[str, Any] | None:
    """Field-by-field differences between two runs (``None`` if either is unknown)."""
    ra, rb = run_detail(conn, a), run_detail(conn, b)
    if ra is None or rb is None:
        return None
    changes: dict[str, Any] = {}
    for f in _RUN_DIFF_FIELDS:
        if ra.get(f) != rb.get(f):
            changes[f] = {"a": ra.get(f), "b": rb.get(f)}
    if ra["args"] != rb["args"]:
        changes["args"] = {"a": ra["args"], "b": rb["args"]}
    ea, eb = set(ra["env_keys"] or []), set(rb["env_keys"] or [])
    if ea != eb:
        changes["env_keys"] = {"only_a": sorted(ea - eb), "only_b": sorted(eb - ea)}
    ma = ra["metrics"] if isinstance(ra["metrics"], dict) else {}
    mb = rb["metrics"] if isinstance(rb["metrics"], dict) else {}
    # `_series` (sparkline samples) always differs between runs; compare the values, not the curves.
    mchg = {
        k: {"a": ma.get(k), "b": mb.get(k)}
        for k in sorted((set(ma) | set(mb)) - {"_series", "_progress", "_checkpoint_at"})
        if ma.get(k) != mb.get(k)
    }
    if mchg:
        changes["metrics"] = mchg
    return {
        "a": a,
        "b": b,
        "same_task": (ra["project"], ra["task_id"]) == (rb["project"], rb["task_id"]),
        "identical": not changes,
        "changes": changes,
        "runs": {
            "a": {k: ra[k] for k in ("run_id", "project", "task_id", "started_at", "finished_at")},
            "b": {k: rb[k] for k in ("run_id", "project", "task_id", "started_at", "finished_at")},
        },
    }
