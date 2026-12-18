"""Handler mixin (extracted from make_handler)."""

from __future__ import annotations

import logging
import math
from typing import Any

from tqdaemon._db_tasks import get_task_status
from tqdaemon.checkpoints import restore_checkpoint
from tqdaemon.config import cfg_bool
from tqdaemon.dbtxn import rollback_quietly
from tqdaemon.dt_utils import iso_utc
from tqdaemon.fsutil import atomic_write_text
from tqdaemon.mutations import approve_task_row
from tqdaemon.operator_features import rotate_token
from tqdaemon.yaml_history import save_previous

# Broad shared namespace so method bodies keep working with minimal churn.
from .deps import (
    _PROJECT_LIMIT_FIELDS,
    UTC,
    Path,
    clear_config_cache,
    create_alert,
    create_token,
    datetime,
    delete_alert,
    enable_task,
    get_config,
    get_task,
    json,
    pause_task,
    request_stop_with_control,
    retry_skip_reason,
    retry_task,
    revoke_token,
    set_config,
    set_project_limit,
    set_task_priority,
    update_alert,
    update_system_alert,
    validate_config,
    write_audit,
)

_log = logging.getLogger(__name__)


class BulkOpError(Exception):
    """A bulk group/suite operation refused for safety (carries the HTTP status and JSON body)."""

    def __init__(self, status: int, payload: dict[str, Any]) -> None:
        super().__init__(payload.get("error", "bulk operation refused"))
        self.status = status
        self.payload = payload


def _qs_first(qs: dict | None, key: str) -> str | None:
    v = (qs or {}).get(key)
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    return None if v is None else str(v)


def _qs_flag(qs: dict | None, key: str) -> bool:
    """True only for explicit truthy values (``?completed=0`` must NOT count as set)."""
    v = _qs_first(qs, key)
    return v is not None and v.strip().lower() in ("1", "true", "yes", "on")


def _parse_limit_float(val: Any) -> float:
    """Finite non-negative float for project/set limits (F-419: reject NaN/Inf)."""
    v = float(val)
    if not math.isfinite(v) or v < 0:
        raise ValueError("non-finite or negative")
    return v


class WriteRoutes:
    def _ownership_gate(self, proj: str, task_id: str, qs: dict) -> str | None:
        """Return an error string if this mutation should be blocked for
        cross-operator ownership, or None to proceed.

        Identity: ``?operator=`` or ``X-TQ-Operator`` (web prefs). Override:
        ``?force=1``. Self-reported like CLI ``TQ_OPERATOR``, not real auth.
        """
        from tqdaemon.ownership import ownership_from_qs

        return ownership_from_qs(self._wconn(), proj, task_id, qs, headers=self.headers)

    def _post_config(self) -> None:
        from tqdaemon.config import VALID_CONFIG_KEYS

        data = self._read_json()
        if data is None:
            return
        errors = []
        parsed_items: list[tuple[str, Any]] = []
        for k, v in data.items():
            err = validate_config(k, v)
            if err:
                errors.append(err)
                continue
            expected_type = VALID_CONFIG_KEYS[k][0]
            parsed_items.append((k, expected_type(v)))
        if errors:
            # All-or-nothing: one invalid key rejects the whole update. Same error shape as other routes.
            self._json({"ok": False, "error": "; ".join(errors), "errors": errors}, status=400)
            return
        from tqdaemon.config_audit import build_config_detail
        from tqdaemon.db import get_config

        before = get_config(self._wconn()) if parsed_items else {}
        if parsed_items:
            from tqdaemon.config import exposure_error

            expo = exposure_error(before, dict(parsed_items))
            if expo:
                self._json({"ok": False, "error": expo, "errors": [expo]}, status=400)
                return
        if parsed_items:
            # F-418: one transaction — matches “All-or-nothing” and project/set limit writes.
            from tqdaemon.db import bump_seed_config_writes

            wdb = self._open_write_conn()
            try:
                wdb.execute("BEGIN IMMEDIATE")
                for k, v in parsed_items:
                    set_config(wdb, k, v, commit=False)
                wdb.commit()
                clear_config_cache()
                bump_seed_config_writes()
            except Exception:
                rollback_quietly(wdb)
                raise
            finally:
                wdb.close()
            self._audit("config", detail=build_config_detail(before, parsed_items))
        self._json({"ok": True})

    def _post_audit_rollback(self, audit_id_s: str) -> None:
        """POST /api/audit/<id>/rollback — restore the config values recorded before that change."""
        from tqdaemon.config_audit import rollback_config_audit

        try:
            audit_id = int(audit_id_s)
        except ValueError:
            self._json({"ok": False, "error": "bad audit id"}, status=400)
            return
        status, body = rollback_config_audit(self._wconn(), audit_id)
        if status == 200 and body["restored"]:
            self._audit("config_rollback", target=str(audit_id), detail=",".join(body["restored"]))
        body.pop("changes", None)
        self._json(body, status=status)

    def _post_project_limits(self, proj_name: str) -> None:
        if not proj_name:
            self.send_error(400)
            return
        data = self._read_json()
        if data is None:
            return
        errors = []
        for field, val in data.items():
            if field not in _PROJECT_LIMIT_FIELDS:
                errors.append(f"Unknown field: {field!r}")
                continue
            try:
                _parse_limit_float(val)
            except (TypeError, ValueError):
                errors.append(f"Invalid value for {field!r}: {val!r}")
        _mn, _mx = data.get("min_tasks"), data.get("max_tasks")
        if not errors and _mn is not None and _mx is not None and 0 < float(_mx) < float(_mn):
            errors.append("min_tasks cannot exceed max_tasks")
        if errors:
            self._json({"ok": False, "error": "; ".join(errors)}, status=400)
            return
        wdb = self._open_write_conn()
        try:
            wdb.execute("BEGIN IMMEDIATE")
            for field, val in data.items():
                if field in _PROJECT_LIMIT_FIELDS:
                    set_project_limit(wdb, proj_name, field, _parse_limit_float(val), commit=False)
            wdb.commit()
            clear_config_cache()
        except Exception:
            rollback_quietly(wdb)
            raise
        finally:
            wdb.close()
        self._audit(
            "project_limits",
            proj_name,
            proj_name,
            ",".join(sorted(k for k in data if k in _PROJECT_LIMIT_FIELDS)),
        )
        self._json({"ok": True})

    def _post_set_node(self) -> None:
        """POST /api/project-sets/node body ``{action: add|remove, path}`` — explicit tree nodes
        (a node may exist and carry limits before any project is assigned to it)."""
        from tqdaemon.project_limits import add_set_node, remove_set_node
        from tqdaemon.project_sets import normalize_path

        data = self._read_json()
        if data is None:
            return
        action = data.get("action")
        raw = data.get("path")
        if action not in ("add", "remove") or not isinstance(raw, str) or not raw.strip():
            self._json({"ok": False, "error": "body.action (add|remove) and body.path required"}, status=400)
            return
        try:
            path = normalize_path(raw.strip())
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, status=400)
            return
        assert path is not None
        conn = self._wconn()
        if action == "add":
            add_set_node(conn, path)
        else:
            members = [
                n
                for n, p in self._projects_ref().items()
                if p.set_path and (p.set_path == path or p.set_path.startswith(path + "/"))
            ]
            if members:
                self._json(
                    {"ok": False, "error": f"set {path} still has projects: {', '.join(sorted(members))}"},
                    status=409,
                )
                return
            remove_set_node(conn, path)
        self._audit(f"set-node-{action}", path, path)
        self._json({"ok": True, "action": action, "path": path})

    def _post_limit_node(self) -> None:
        """POST /api/limits/node ``{kind: root|set|project, path, fields: {...}}`` — one node's caps."""
        from tqdaemon.limit_tree import write_limit_node

        data = self._read_json()
        if data is None:
            return
        kind = str(data.get("kind") or "")
        path = str(data.get("path") or "").strip()
        fields = data.get("fields")
        if not isinstance(fields, dict):
            self._json({"ok": False, "error": "body.fields must be an object"}, status=400)
            return
        if kind == "set":
            from tqdaemon.project_sets import normalize_path

            try:
                path = normalize_path(path) or ""
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, status=400)
                return
        err = write_limit_node(self._wconn(), kind, path, fields)
        if err:
            self._json({"ok": False, "error": err}, status=400)
            return
        self._audit("limits", kind, path or "all", json.dumps(fields, sort_keys=True)[:200])
        self._json({"ok": True})

    def _post_set_limits(self) -> None:
        """POST /api/set-limits body ``{set: path, ...fields}`` — set-level limit defaults."""
        from tqdaemon.db import set_set_limit
        from tqdaemon.project_sets import normalize_path

        data = self._read_json()
        if data is None:
            return
        raw_path = data.get("set")
        if not isinstance(raw_path, str) or not raw_path.strip():
            self._json({"ok": False, "error": "body.set required"}, status=400)
            return
        try:
            path = normalize_path(raw_path.strip())
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, status=400)
            return
        assert path is not None
        errors: list[str] = []
        fields = {k: v for k, v in data.items() if k in _PROJECT_LIMIT_FIELDS}
        if not fields:
            self._json({"ok": False, "error": "no limit fields in body"}, status=400)
            return
        for field, val in fields.items():
            try:
                _parse_limit_float(val)
            except (TypeError, ValueError):
                errors.append(f"Invalid value for {field!r}: {val!r}")
        _mn, _mx = fields.get("min_tasks"), fields.get("max_tasks")
        if not errors and _mn is not None and _mx is not None and 0 < float(_mx) < float(_mn):
            errors.append("min_tasks cannot exceed max_tasks")
        if errors:
            self._json({"ok": False, "error": "; ".join(errors)}, status=400)
            return
        parsed = {k: _parse_limit_float(v) for k, v in fields.items()}
        wdb = self._open_write_conn()
        try:
            wdb.execute("BEGIN IMMEDIATE")
            for field, val in parsed.items():
                set_set_limit(wdb, path, field, val, commit=False)
            wdb.commit()
        except Exception:
            rollback_quietly(wdb)
            raise
        finally:
            wdb.close()
        self._audit(
            "set-limit-set",
            None,
            path,
            ",".join(sorted(parsed)),
        )
        self._json({"ok": True, "set": path, "limits": dict(parsed)})

    def _post_projects_bulk(self) -> None:
        """POST /api/projects/bulk body ``{projects: [...], action}`` — fan-out freeze/pause/stop."""
        data = self._read_json()
        if data is None:
            return
        action = data.get("action")
        names = data.get("projects")
        if action not in ("freeze", "unfreeze", "pause", "resume", "stop-all"):
            self._json({"ok": False, "error": "action must be freeze|unfreeze|pause|resume|stop-all"}, status=400)
            return
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
            self._json({"ok": False, "error": "body.projects must be a non-empty string list"}, status=400)
            return
        known = self._projects_ref()
        missing = [n for n in names if n not in known]
        if missing:
            self._json({"ok": False, "error": f"unknown projects: {', '.join(missing)}"}, status=404)
            return
        from tqdaemon.db import get_running_tasks, set_project_frozen, set_project_paused

        home = Path(self._db_path).parent
        affected = list(names)
        stopped = 0
        if action in ("freeze", "unfreeze"):
            frozen = action == "freeze"
            for name in affected:
                set_project_frozen(self._wconn(), name, frozen)
        elif action in ("pause", "resume"):
            paused = action == "pause"
            for name in affected:
                set_project_paused(self._wconn(), name, paused)
        else:
            member_set = set(affected)
            for row in get_running_tasks(self._rconn()):
                if row["project"] in member_set:
                    request_stop_with_control(self._wconn(), home, row["project"], row["task_id"])
                    stopped += 1
        self._audit(
            f"projects-bulk-{action}",
            None,
            ",".join(affected[:8]) + ("…" if len(affected) > 8 else ""),
            f"n={len(affected)}" + (f" stopped={stopped}" if action == "stop-all" else ""),
        )
        payload: dict[str, Any] = {"ok": True, "projects": affected, "action": action}
        if action == "stop-all":
            payload["stopped"] = stopped
        self._json(payload)

    def _post_remove_task(self, path: str, qs: dict) -> None:
        """POST /api/remove/<project>/<task_id>[?operator=&force=1] — unregister a task (runs kept)."""
        from tqdaemon.db import remove_task

        proj, task_id = self._split2(path[len("/api/remove/") :])
        if (
            self._rconn().execute("SELECT 1 FROM tasks WHERE project = ? AND task_id = ?", (proj, task_id)).fetchone()
            is None
        ):
            self._json({"ok": False, "error": f"task not found: {proj}/{task_id}"}, status=404)
            return
        own_err = self._ownership_gate(proj, task_id, qs)
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        err = remove_task(self._wconn(), proj, task_id)
        if err is None:
            self._audit("remove", proj, task_id)
        self._json({"ok": err is None, "error": err}, status=200 if err is None else 409)

    def _project_set_members(self, set_path: str) -> tuple[list[str] | None, str | None, int]:
        """Resolve subtree members for a set path. Returns (members, error, http_status)."""
        from tqdaemon.project_sets import node_exists, normalize_path, projects_in_subtree

        try:
            node = normalize_path(set_path)
        except ValueError as exc:
            return None, str(exc), 400
        if node is None:
            return None, "set path required", 400
        projs = self._projects_ref()
        if not node_exists(projs, node):
            return None, f"unknown set path: {node}", 404
        members = projects_in_subtree(projs, node)
        if not members:
            return None, f"set path {node!r} has no projects", 400
        return members, None, 200

    def _post_project_set_action(self, action: str) -> None:
        """POST /api/project-set/{freeze,unfreeze,pause,resume,stop-all} body ``{set}``."""
        data = self._read_json()
        if data is None:
            return
        set_path = data.get("set")
        if not isinstance(set_path, str) or not set_path.strip():
            self._json({"ok": False, "error": "body.set required"}, status=400)
            return
        members, err, status = self._project_set_members(set_path.strip())
        if err or members is None:
            self._json({"ok": False, "error": err}, status=status)
            return
        from tqdaemon.db import set_project_frozen, set_project_paused
        from tqdaemon.project_sets import normalize_path

        node = normalize_path(set_path.strip())
        affected: list[str] = []
        stopped = 0
        home = Path(self._db_path).parent
        if action in ("freeze", "unfreeze"):
            frozen = action == "freeze"
            for name in members:
                set_project_frozen(self._wconn(), name, frozen)
                affected.append(name)
        elif action in ("pause", "resume"):
            paused = action == "pause"
            for name in members:
                set_project_paused(self._wconn(), name, paused)
                affected.append(name)
        elif action == "stop-all":
            from tqdaemon.db import get_running_tasks

            member_set = set(members)
            for row in get_running_tasks(self._rconn()):
                if row["project"] in member_set:
                    request_stop_with_control(self._wconn(), home, row["project"], row["task_id"])
                    stopped += 1
            affected = list(members)
        else:
            self._json({"ok": False, "error": f"unknown action {action}"}, status=400)
            return
        self._audit(
            f"project-set-{action}",
            None,
            node,
            f"n={len(affected)}" + (f" stopped={stopped}" if action == "stop-all" else ""),
        )
        payload: dict[str, Any] = {"ok": True, "set": node, "projects": affected}
        if action == "stop-all":
            payload["stopped"] = stopped
        self._json(payload)

    def _post_project_assign_set(self, project: str) -> None:
        """POST /api/project/<project>/set body ``{set: path|null}``."""
        if not project:
            self._send_error_json(400, "missing project")
            return
        data = self._read_json()
        if data is None:
            return
        if "set" not in data:
            self._json({"ok": False, "error": "body.set required (string or null)"}, status=400)
            return
        raw = data.get("set")
        if raw is not None and not isinstance(raw, str):
            self._json({"ok": False, "error": "body.set must be string or null"}, status=400)
            return
        home = Path(self._db_path).parent
        if project not in self._projects_ref():
            self._json({"ok": False, "error": f"project {project!r} not registered"}, status=404)
            return
        from tqdaemon.config import load_projects
        from tqdaemon.project_sets import normalize_path, set_project_set

        try:
            path_n = normalize_path(raw) if raw is not None else None
            prev = set_project_set(home, project, path_n)
        except (KeyError, ValueError) as exc:
            self._json({"ok": False, "error": str(exc)}, status=400)
            return
        try:
            from tqdaemon.config import replace_registry

            replace_registry(self._projects_ref(), load_projects(home))
        except Exception as exc:  # noqa: BLE001 - keep write; report reload failure
            self._json({"ok": True, "project": project, "set": path_n, "previous": prev, "reload_error": str(exc)})
            return
        self._audit("project-set-assign", project, path_n or "", f"previous={prev or ''}")
        self._json({"ok": True, "project": project, "set": path_n, "previous": prev})

    def _post_project_sets_rename(self) -> None:
        """POST /api/project-sets/rename body ``{from, to}``."""
        data = self._read_json()
        if data is None:
            return
        old = data.get("from")
        new = data.get("to")
        if not isinstance(old, str) or not isinstance(new, str):
            self._json({"ok": False, "error": "body.from and body.to required"}, status=400)
            return
        home = Path(self._db_path).parent
        from tqdaemon.config import load_projects
        from tqdaemon.project_sets import rename_set_prefix

        try:
            affected = rename_set_prefix(home, old, new)
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, status=400)
            return
        try:
            fresh = load_projects(home)
            ref = self._projects_ref()
            ref.clear()
            ref.update(fresh)
        except Exception as exc:  # noqa: BLE001
            self._json(
                {
                    "ok": True,
                    "from": old,
                    "to": new,
                    "projects": affected,
                    "reload_error": str(exc),
                }
            )
            return
        self._audit("project-set-rename", None, new, f"from={old} n={len(affected)}")
        self._json({"ok": True, "from": old, "to": new, "projects": affected})

    def _post_remove_project(self, project: str, qs: dict) -> None:
        """POST /api/project/remove/<project>[?force=1] — delete a project's tasks and runs.

        Refuses while any of its tasks runs unless force=1 (does not touch projects.yaml)."""
        if not project:
            self._send_error_json(400, "missing project")
            return
        conn = self._wconn()
        running = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE project = ? AND status = 'running'", (project,)
        ).fetchone()[0]
        if running and not _qs_flag(qs, "force"):
            self._json(
                {"ok": False, "error": f"{running} task(s) running in {project}; stop them or force"}, status=409
            )
            return
        n_tasks = conn.execute("DELETE FROM tasks WHERE project = ?", (project,)).rowcount
        n_runs = conn.execute("DELETE FROM runs WHERE project = ?", (project,)).rowcount
        conn.commit()
        self._audit("remove_project", project, project, f"{n_tasks} tasks, {n_runs} runs")
        self._json({"ok": True, "tasks": n_tasks, "runs": n_runs})

    def _post_release_project(self, project: str) -> None:
        """POST /api/project/release/<project> — drop queue-dir watch so the folder can move (F-240)."""
        if not project:
            self._send_error_json(400, "missing project")
            return
        from tqdaemon.project_relocate import count_running

        running = count_running(self._rconn(), project)
        if running:
            self._json(
                {"ok": False, "error": f"{running} task(s) running in {project}; stop them first"},
                status=409,
            )
            return
        fn = getattr(self, "_release_project", None) or getattr(self._ctx, "release_project", None)
        if fn is None:
            self._json(
                {"ok": False, "error": "release requires a running daemon with file watches"},
                status=503,
            )
            return
        result = fn(project)
        if not result.get("ok"):
            self._json(result, status=404 if "not" in str(result.get("error", "")).lower() else 400)
            return
        self._audit("release", project, project)
        self._json(result)

    def _post_rename_project(self, project: str) -> None:
        """POST /api/project/rename/<old> body ``{new, dry_run?, alias?}`` — rename a project id with its history."""
        data = self._read_json() or {}
        new = str(data.get("new") or "").strip()
        if not project or not new:
            self._send_error_json(400, "body must include new")
            return
        dry_run, keep_alias = bool(data.get("dry_run")), bool(data.get("alias", True))
        fn = getattr(self, "_rename_project", None) or getattr(self._ctx, "rename_project", None)
        if fn is None:
            self._json({"ok": False, "error": "rename requires a running daemon"}, status=503)
            return
        result = fn(project, new, dry_run, keep_alias)
        status = 200 if result.get("ok") else (404 if "not registered" in str(result.get("error", "")) else 409)
        if result.get("ok") and not dry_run:
            self._audit("project_rename", new, project, new)
        self._json(result, status=status)

    def _post_relocate_project(self, project: str) -> None:
        """POST /api/project/relocate/<project> body ``{new_root}`` — rewrite root + yaml_source (F-240)."""
        if not project:
            self._send_error_json(400, "missing project")
            return
        data = self._read_json() or {}
        new_root = str(data.get("new_root") or "").strip()
        if not new_root:
            self._send_error_json(400, "body must include new_root")
            return
        from tqdaemon.project_relocate import count_running

        running = count_running(self._rconn(), project)
        if running:
            self._json(
                {"ok": False, "error": f"{running} task(s) running in {project}; stop them first"},
                status=409,
            )
            return
        fn = getattr(self, "_relocate_project", None) or getattr(self._ctx, "relocate_project", None)
        if fn is None:
            self._json(
                {"ok": False, "error": "relocate requires a running daemon"},
                status=503,
            )
            return
        if data.get("async"):
            from tqdaemon import jobs

            def _job() -> dict:
                return fn(project, new_root)

            try:
                job_id = jobs.submit("relocate", _job)
            except jobs.JobRegistryFull as exc:
                self._json({"ok": False, "error": str(exc)}, status=503)
                return
            self._audit("relocate", project, project, f"async job {job_id} → {new_root}")
            self._json({"ok": True, "job": job_id}, status=202)
            return
        result = fn(project, new_root)
        status = 200
        if not result.get("ok"):
            err = str(result.get("error") or "")
            status = 409 if "running" in err else 400
            if "not" in err.lower() and "found" in err.lower():
                status = 404
        else:
            self._audit("relocate", project, project, new_root)
        self._json(result, status=status)

    def _post_priority(self, path: str, qs: dict) -> None:
        rest = path[len("/api/priority/") :]
        # Single parse: project/task_id/N
        try:
            proj, rem = self._split2(rest)
            task_id, sep, prio_s = rem.rpartition("/")
            if not sep or not task_id:
                raise ValueError("missing task_id")
            prio = int(prio_s)
            if not 0 <= prio <= 100:
                raise ValueError("priority out of range")
        except ValueError:
            self._send_error_json(400, "priority must be an integer 0-100 (path: project/task_id/N)")
            return
        own_err = self._ownership_gate(proj, task_id, qs)
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        set_task_priority(self._wconn(), proj, task_id, prio)
        self._audit("priority", proj, task_id, str(prio))
        self._json({"ok": True})

    def _post_mark_processed(self, path: str, qs: dict | None = None) -> None:
        proj, task_id = self._split2(path[len("/api/mark-processed/") :])
        own_err = self._ownership_gate(proj, task_id, qs or {})  # F-305: like stop/hold/priority
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        now = iso_utc(datetime.now(UTC))
        cur = self._wconn().execute(
            "UPDATE tasks SET processed_at = ? WHERE project = ? AND task_id = ?",
            (now, proj, task_id),
        )
        self._wconn().commit()
        if not (cur.rowcount or 0):
            self._json({"ok": False, "error": f"task not found: {proj}/{task_id}"}, status=404)
            return
        self._audit("mark_processed", proj, task_id)
        self._json({"ok": True})

    def _post_stop(self, path: str, qs: dict) -> None:
        proj, task_id = self._split2(path[len("/api/stop/") :])
        if (
            self._rconn().execute("SELECT 1 FROM tasks WHERE project = ? AND task_id = ?", (proj, task_id)).fetchone()
            is None
        ):
            self._json({"ok": False, "error": f"task not found: {proj}/{task_id}"}, status=404)
            return
        own_err = self._ownership_gate(proj, task_id, qs)
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        reason = ((qs.get("reason") or [""])[0] or "").strip()[:200]
        if reason:
            # R9: operator-supplied reason on the latest run (shown in notifications and history).
            from tqdaemon.db import set_run_stop_reason

            run_row = (
                self._rconn()
                .execute(
                    "SELECT run_id FROM runs WHERE project=? AND task_id=? ORDER BY run_id DESC LIMIT 1",
                    (proj, task_id),
                )
                .fetchone()
            )
            if run_row:
                set_run_stop_reason(self._wconn(), run_row["run_id"], reason)
        from tqdaemon.eta import task_eta

        # Tasks are mostly stopped for being too slow: report how much was left at this moment.
        eta = task_eta(self._rconn(), proj, task_id)
        hard = ((qs.get("hard") or ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
        out = self._stop_one(proj, task_id, hard=hard)
        if eta and "remaining_sec" in eta:
            out["eta"] = eta
        self._json(out)

    def _stop_one(self, proj: str, task_id: str, *, hard: bool = False) -> dict[str, Any]:
        conn = self._wconn()
        # Short-circuit: queued tasks have no running process — mark interrupted
        # immediately instead of waiting for daemon pickup. The status guard is in the
        # UPDATE itself so a task the daemon claimed a moment ago is not overwritten.
        from tqdaemon._db_tasks import transition_task
        from tqdaemon._time import _now

        changed = transition_task(conn, proj, task_id, to="interrupted", from_="queued", finished=True, now=_now())
        conn.commit()
        if changed:
            self._audit("stop", proj, task_id)
            return {"ok": True, "final_status": "interrupted"}
        request_stop_with_control(
            conn, Path(self._db_path).parent, proj, task_id, requested_by=self._requester(), hard=hard
        )
        self._audit("stop_hard" if hard else "stop", proj, task_id)
        return {"ok": True, "hard": hard}

    def _post_hold(self, path: str, qs: dict) -> None:
        """POST /api/hold/<project>/<task_id>?duration_sec=&reason= — cooperative in-process idle."""
        from tqdaemon.db import write_control_action

        proj, task_id = self._split2(path[len("/api/hold/") :])
        row = get_task(self._rconn(), proj, task_id)
        if row is None:
            self._json({"ok": False, "error": f"task not found: {proj}/{task_id}"}, status=404)
            return
        if row["status"] != "running":
            self._json({"ok": False, "error": f"task is not running (status={row['status']})"}, status=409)
            return
        own_err = self._ownership_gate(proj, task_id, qs)
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        from tqdaemon.mutations import parse_hold_seconds

        duration_sec, dur_err = parse_hold_seconds((qs.get("duration_sec") or [None])[0])
        if dur_err:
            self._json({"ok": False, "error": f"duration_sec: {dur_err}"}, status=400)
            return
        reason = ((qs.get("reason") or [""])[0] or "").strip()[:200] or None
        home = Path(self._db_path).parent
        path_ctrl = write_control_action(
            home,
            proj,
            task_id,
            "hold",
            requested_by=self._requester(),
            duration_sec=duration_sec,
            reason=reason,
        )
        import json as _json
        import time as _time

        until = _time.time() + duration_sec
        try:
            data = _json.loads(path_ctrl.read_text(encoding="utf-8"))
            until = float(data.get("until") or until)
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        self._audit("hold", proj, task_id)
        self._json({"ok": True, "until": until, "duration_sec": duration_sec, "reason": reason})

    def _post_unhold(self, path: str, qs: dict) -> None:
        """POST /api/unhold/<project>/<task_id> — clear cooperative hold."""
        from tqdaemon.db import clear_control_file

        proj, task_id = self._split2(path[len("/api/unhold/") :])
        row = get_task(self._rconn(), proj, task_id)
        if row is None:
            self._json({"ok": False, "error": f"task not found: {proj}/{task_id}"}, status=404)
            return
        own_err = self._ownership_gate(proj, task_id, qs)
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        clear_control_file(Path(self._db_path).parent, proj, task_id)
        self._audit("unhold", proj, task_id)
        self._json({"ok": True})

    def _post_approve(self, path: str, qs: dict) -> None:
        """POST /api/approve/<project>/<task_id> — grant one start to a requires_approval task."""
        proj, task_id = self._split2(path[len("/api/approve/") :])
        result = approve_task_row(self._wconn(), proj, task_id)
        if result["ok"]:
            self._audit("approve", proj, task_id)
        self._json(result, status=200 if result["ok"] else 404)

    def _post_sse_ticket(self) -> None:
        """POST /api/sse-ticket — mint a short-lived ticket for EventSource URLs (see sse_ticket)."""
        from tqdaemon.auth import extract_request_token
        from tqdaemon.sse_ticket import TICKET_TTL_SEC, issue_ticket

        token = extract_request_token(dict(self.headers))
        if not token:
            # Loopback/no-auth callers need no ticket: the stream is open to them already.
            self._json({"ticket": None, "ttl_sec": 0})
            return
        self._json({"ticket": issue_ticket(token), "ttl_sec": TICKET_TTL_SEC})

    def _post_run_rerun(self, run_id_s: str) -> None:
        """POST /api/runs/<id>/rerun — re-queue the run's task with that run's recorded args.

        The args snapshot replaces the task's argv tail for one run, so it is subject to the
        same ``overridable_args`` allowlist as ``args_override`` on the retry route.
        """
        from tqdaemon.db import (
            check_arg_overrides,
            clear_args_override,
            retry_task,
            set_args_override,
        )

        try:
            run_id = int(run_id_s)
        except ValueError:
            self._json({"ok": False, "error": "invalid run id"}, status=400)
            return
        conn = self._wconn()
        run = conn.execute("SELECT project, task_id, args_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if run is None:
            self._json({"ok": False, "error": "run not found"}, status=404)
            return
        try:
            args = json.loads(run["args_json"]) if run["args_json"] else None
        except ValueError:
            args = None
        if not isinstance(args, list):
            self._json({"ok": False, "error": "run has no recorded args"}, status=409)
            return
        project, task_id = run["project"], run["task_id"]
        own_err = self._ownership_gate(project, task_id, self._query())
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        row = get_task(conn, project, task_id)
        if row is None:
            self._json({"ok": False, "error": "task not found"}, status=404)
            return
        args = [str(x) for x in args]
        err = check_arg_overrides(row, args)
        if err:
            self._json({"ok": False, "error": err}, status=409)
            return
        set_args_override(conn, project, task_id, args)
        if not retry_task(conn, project, task_id, home=Path(self._db_path).parent):
            clear_args_override(conn, project, task_id)
            self._json(
                {"ok": False, "error": f"cannot retry task with status '{row['status']}'"},
                status=409,
            )
            return
        self._audit("rerun", project, task_id, f"run={run_id}")
        self._json({"ok": True, "project": project, "task_id": task_id, "from_run": run_id})

    _BULK_ACTIONS = ("stop", "priority", "pause", "resume")
    _BULK_MAX = 5000

    def _post_tasks_bulk(self, qs: dict) -> None:
        """POST /api/tasks/bulk — one request instead of N serial POSTs.

        Body: ``{action: stop|priority|pause|resume, tasks: ["project/task_id", …],
        priority?: 0-100}``. Per-task failures are reported in ``results``; the call
        itself is 200 unless the body is malformed. Retry stays on ``/api/tasks/retry-batch``.
        """
        data = self._read_json()
        if data is None:
            return
        action = data.get("action")
        tasks = data.get("tasks")
        if action not in self._BULK_ACTIONS:
            self._json(
                {"ok": False, "error": f"action must be one of {list(self._BULK_ACTIONS)}"},
                status=400,
            )
            return
        if not isinstance(tasks, list) or not tasks or len(tasks) > self._BULK_MAX:
            self._json(
                {"ok": False, "error": f"tasks must be a list of 1-{self._BULK_MAX} 'project/task_id'"},
                status=400,
            )
            return
        prio = None
        if action == "priority":
            try:
                prio = int(data.get("priority"))
                if not 0 <= prio <= 100:
                    raise ValueError
            except (TypeError, ValueError):
                self._json({"ok": False, "error": "priority must be an integer 0-100"}, status=400)
                return
        keys: list[tuple[str, str]] = []
        for raw in tasks:
            s = str(raw)
            proj, sep, tid = s.partition("/")
            if not sep or not proj or not tid:
                self._json({"ok": False, "error": f"bad task id (need project/task): {s}"}, status=400)
                return
            keys.append((proj, tid))
        results: list[dict[str, Any]] = []
        for proj, tid in keys:
            item: dict[str, Any] = {"task": f"{proj}/{tid}"}
            try:
                own_err = self._ownership_gate(proj, tid, qs)
                if own_err:
                    item.update(ok=False, error=own_err)
                elif action == "stop":
                    item.update(self._stop_one(proj, tid))
                elif action == "priority":
                    set_task_priority(self._wconn(), proj, tid, prio)
                    self._audit("priority", proj, tid, str(prio))
                    item["ok"] = True
                else:
                    # F-264: mutations go through the write TLS conn (same as priority).
                    if action == "pause":
                        ok, err = pause_task(self._wconn(), proj, tid)
                    else:
                        ok, err = enable_task(self._wconn(), proj, tid)
                    if ok:
                        self._audit("enable", proj, tid, f"enabled={int(action == 'resume')}")
                    item["ok"] = bool(ok)
                    if err:
                        item["error"] = err
            except Exception as exc:  # noqa: BLE001 - one bad task must not abort the rest; one bad task must not abort the rest
                item.update(ok=False, error=str(exc))
            results.append(item)
        failed = sum(1 for r in results if not r.get("ok"))
        self._json({"ok": failed == 0, "action": action, "total": len(results), "failed": failed, "results": results})

    # ------------------------------------------------------------------

    def _group_rows(self, conn: Any, grp_name: str, project: str | None, statuses: Any) -> list[Any]:
        """Rows of a group (optionally project-scoped) in ``statuses``.

        The empty group name means "ungrouped" and is only meaningful per project: unscoped it
        matches EVERY project's ungrouped tasks (2026-10-02 incident: "Restart all" re-queued ~70
        completed tasks), so it is rejected without ``project``.
        """
        if grp_name == "":
            if not project:
                raise BulkOpError(
                    400,
                    {
                        "ok": False,
                        "error": "ungrouped bulk operations require ?project=<name> "
                        "(an empty group name matches every project)",
                    },
                )
            where = "(grp IS NULL OR grp = '') AND project = ?"
            params: list[Any] = [project]
        else:
            where = "grp = ?"
            params = [grp_name]
            if project:
                where += " AND project = ?"
                params.append(project)
        ordered = sorted(statuses)
        placeholders = ",".join("?" * len(ordered))
        return conn.execute(
            f"SELECT project, task_id, status FROM tasks WHERE {where} AND status IN ({placeholders})",  # noqa: S608
            (*params, *ordered),
        ).fetchall()

    def _group_stop(self, grp_name: str, qs: dict | None = None) -> dict[str, Any]:
        """Stop all running tasks in a group (``?project=`` scopes; required for ungrouped)."""
        project = _qs_first(qs, "project")
        conn = self._wconn()
        rows = self._group_rows(conn, grp_name, project, {"running"})
        if _qs_flag(qs, "dry_run"):
            return {"ok": True, "dry_run": True, "would_stop": len(rows)}
        stopped = 0
        for row in rows:
            try:
                request_stop_with_control(conn, Path(self._db_path).parent, row["project"], row["task_id"])
                stopped += 1
            except Exception:  # noqa: BLE001 - one stop failure must not stop the others
                _log.debug("bulk stop of one task failed", exc_info=True)
        self._audit("group-stop", project or "", grp_name, f"n={stopped}")
        return {"ok": True, "stopped": stopped}

    def _group_retry(self, grp_name: str, qs: dict | None = None) -> dict[str, Any]:
        """Retry tasks in a group.

        * ``?project=`` scopes the group (required for the empty/ungrouped name).
        * Completed tasks are included only with an explicit ``?completed=1`` ("Restart all").
        * Restart-all must be confirmed with ``?confirm=<N>`` where N is the exact number of tasks
          that would be re-queued (409 + ``would_retry`` otherwise); ``?dry_run=1`` only counts.
        """
        from tqdaemon._db_tasks import RETRYABLE_STATUSES

        project = _qs_first(qs, "project")
        include_completed = _qs_flag(qs, "completed")
        statuses = RETRYABLE_STATUSES if include_completed else RETRYABLE_STATUSES - {"completed"}
        conn = self._wconn()
        rows = self._group_rows(conn, grp_name, project, statuses)
        n_completed = sum(1 for r in rows if r["status"] == "completed")
        if _qs_flag(qs, "dry_run"):
            return {
                "ok": True,
                "dry_run": True,
                "would_retry": len(rows),
                "completed_included": n_completed,
            }
        if include_completed:
            confirm = _qs_first(qs, "confirm")
            if confirm is None or confirm != str(len(rows)):
                raise BulkOpError(
                    409,
                    {
                        "ok": False,
                        "error": "restart-all needs confirmation: repeat with confirm=<would_retry>",
                        "would_retry": len(rows),
                        "completed_included": n_completed,
                    },
                )
        retried = 0
        home = Path(self._db_path).parent
        for row in rows:
            if retry_task(conn, row["project"], row["task_id"], home=home, force_enable=include_completed):
                retried += 1
        self._audit(
            "group-retry",
            project or "",
            grp_name,
            f"n={retried} completed={include_completed}",
        )
        return {"ok": True, "retried": retried}

    def _suite_retry(self, suite_name: str, qs: dict | None = None) -> dict[str, Any]:
        """Retry all retryable tasks in a named suite (incl. completed by design).

        An empty suite name would match every task without a suite, so it is rejected.
        """
        from tqdaemon._db_tasks import RETRYABLE_STATUSES

        if not suite_name.strip():
            raise BulkOpError(400, {"ok": False, "error": "suite name required"})
        project = _qs_first(qs, "project")
        conn = self._wconn()
        ordered = sorted(RETRYABLE_STATUSES)
        placeholders = ",".join("?" * len(ordered))
        where = "suite = ?"
        params: list[Any] = [suite_name]
        if project:
            where += " AND project = ?"
            params.append(project)
        rows = conn.execute(
            f"SELECT project, task_id FROM tasks WHERE {where} AND status IN ({placeholders})",  # noqa: S608
            (*params, *ordered),
        ).fetchall()
        retried = 0
        home = Path(self._db_path).parent
        for row in rows:
            if retry_task(conn, row["project"], row["task_id"], home=home):
                retried += 1
        self._audit("suite-retry", project or "", suite_name, f"n={retried}")
        return {"ok": True, "retried": retried}

    def _task_retry(self, project: str, task_id: str) -> None:
        """F1: POST /api/tasks/<project>/<task_id>/retry — re-queue a retryable task.

        Optional JSON body: ``args_override`` (list), ``downstream`` (bool),
        ``enable_downstream`` (bool).
        """
        extra: dict[str, Any] = {}
        data = self._read_json()
        if data is None:
            return
        extra = data
        conn = self._wconn()
        # F-252: ownership gate (parity with stop/hold/remove).
        own_err = self._ownership_gate(project, task_id, self._query())
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        if extra.get("enable_downstream"):
            from tqdaemon.db import collect_downstream_task_ids, get_config, parse_task_yaml, upsert_task
            from tqdaemon.yaml_patch import patch_task_yaml

            ids = [task_id] + collect_downstream_task_ids(conn, project, task_id)
            proj = self._projects_ref().get(project)
            enabled: list[str] = []
            if proj is not None:
                allow_remote = cfg_bool(get_config(conn), "notify_allow_remote")
                for tid in ids:
                    row = get_task(conn, project, tid)
                    if row is None or not row["yaml_source"]:
                        continue
                    path = Path(row["yaml_source"])
                    if not path.is_file():
                        continue
                    try:
                        patch_task_yaml(path, {"enabled": True}, task_id=tid)
                        upsert_task(
                            conn,
                            parse_task_yaml(path, proj, allow_remote_notify=allow_remote),
                        )
                        enabled.append(tid)
                    except Exception:  # noqa: BLE001 - an enable failure skips that task
                        continue
            extra = {**extra, "_enabled": enabled}
        if extra.get("downstream") or extra.get("enable_downstream"):
            from tqdaemon.db import retry_task_with_downstream

            result = retry_task_with_downstream(conn, project, task_id, home=Path(self._db_path).parent)
            requeued = result["requeued"]
            if not requeued:
                row = get_task_status(conn, project, task_id)
                if not row:
                    self._json({"ok": False, "error": "task not found"}, status=404)
                else:
                    self._json(
                        {
                            "ok": False,
                            "error": f"cannot retry task with status '{row['status']}' (and no retryable downstream)",
                            "requeued": [],
                            "skipped": result["skipped"],
                            "enabled": extra.get("_enabled") or [],
                        },
                        status=409,
                    )
                return
            self._json(
                {
                    "ok": True,
                    "requeued": requeued,
                    "skipped": result["skipped"],
                    "enabled": extra.get("_enabled") or [],
                }
            )
            return
        # F-086: write override while still terminal, then retry (avoids claim race).
        override = extra.get("args_override")
        override_written = False
        if isinstance(override, list):
            from tqdaemon.db import check_arg_overrides, set_args_override

            full_row = get_task(conn, project, task_id)
            if full_row is None:
                self._json({"ok": False, "error": "task not found"}, status=404)
                return
            err = check_arg_overrides(full_row, [str(x) for x in override])
            if err:
                self._json({"ok": False, "error": err}, status=409)
                return
            set_args_override(conn, project, task_id, [str(x) for x in override])
            override_written = True
        home = Path(self._db_path).parent
        from tqdaemon._db_tasks import run_summary

        runs_before = run_summary(conn, project, task_id)["run_number"]
        ok = retry_task(conn, project, task_id, home=home)
        if not ok:
            skip = retry_skip_reason(conn, project, task_id)
            if skip == "disabled":
                # Explicit user retry re-enables the task in DB (YAML stays unchanged;
                # next sync may re-disable it after the task completes).
                conn.execute(
                    "UPDATE tasks SET enabled = 1 WHERE project = ? AND task_id = ?",
                    (project, task_id),
                )
                conn.commit()
                ok = retry_task(conn, project, task_id, home=home)
        if not ok:
            if override_written:
                from tqdaemon.db import clear_args_override

                clear_args_override(conn, project, task_id)  # don't leak into a later run
            skip = retry_skip_reason(conn, project, task_id)
            row = get_task_status(conn, project, task_id)
            if not row:
                self._json({"ok": False, "error": "task not found"})
            elif skip == "max_attempts":
                self._json(
                    {"ok": False, "error": "max_attempts reached"},
                    status=409,
                )
            elif skip == "disabled":
                self._json(
                    {"ok": False, "error": "task is disabled"},
                    status=409,
                )
            else:
                self._json(
                    {"ok": False, "error": f"cannot retry task with status '{row['status']}'"},
                    status=409,
                )
            return
        self._json({"ok": True, "run_number_before": runs_before})

    def _task_hint_reset(self, project: str, task_id: str) -> None:
        """POST /api/tasks/<project>/<task_id>/hint-reset — clear peak samples feeding RAM hints."""
        from tqdaemon.task_service import reset_task_peaks

        if self._owner_refused(project, task_id):  # F-383
            return
        data = self._read_json() or {}
        run_id = data.get("run_id")
        if run_id is not None:
            try:
                run_id = int(run_id)
            except (TypeError, ValueError):
                self._json({"ok": False, "error": "run_id must be an integer"}, status=400)
                return
        n = reset_task_peaks(self._wconn(), project, task_id, run_id=run_id)
        if n == 0:
            self._json({"ok": False, "error": "no finished runs to reset"}, status=404)
            return
        self._audit("hint-reset", project, task_id, f"n={n}")
        self._json({"ok": True, "cleared": n})

    def _task_claim(self, project: str, task_id: str) -> None:
        """F-261: POST /api/tasks/<project>/<task_id>/claim — set started_by from operator."""
        data = self._read_json()
        if data is None:
            return
        qs = self._query()
        from tqdaemon.ownership import _qs_first

        operator = _qs_first(qs, "operator")
        if not operator:
            raw = self.headers.get("X-TQ-Operator") if self.headers else None
            operator = (str(raw).strip() if raw else "") or None
        if not operator:
            self._json(
                {"ok": False, "error": "operator required (TQ_OPERATOR / ?operator= / X-TQ-Operator)"},
                status=400,
            )
            return
        conn = self._wconn()
        row = get_task(conn, project, task_id)
        if row is None:
            self._json({"ok": False, "error": "task not found"}, status=404)
            return
        prev = row["started_by"] if "started_by" in row.keys() else None
        from tqdaemon.db import set_started_by

        set_started_by(conn, project, task_id, operator, overwrite=True)
        self._audit("claim", project, task_id, f"from={prev or ''} to={operator}")
        self._json({"ok": True, "previous": prev or "", "started_by": operator})

    def _task_retry_batch(self) -> None:
        """POST /api/tasks/retry-batch — batch re-queue in one SQLite transaction.

        Body: ``{project?, status?: str|list, task_ids?: ["p/t", …]}``.
        """
        from tqdaemon.db import (
            RETRYABLE_STATUSES,
            get_all_tasks,
            retry_tasks_batch,
        )

        data = self._read_json()
        if data is None:
            return
        keys: list[tuple[str, str]] = []
        task_ids = data.get("task_ids") or []
        if isinstance(task_ids, list) and task_ids:
            for raw in task_ids:
                s = str(raw)
                if "/" not in s:
                    self._json(
                        {"ok": False, "error": f"bad task_id (need project/task): {s}"},
                        status=400,
                    )
                    return
                p, t = s.split("/", 1)
                keys.append((p, t))
        else:
            project = data.get("project")
            if not project:
                self._json(
                    {"ok": False, "error": "project or task_ids required"},
                    status=400,
                )
                return
            raw_status = data.get("status")
            if raw_status is None:
                # Completed tasks are re-run only on an explicit status filter (2026-10-02 incident).
                statuses = set(RETRYABLE_STATUSES) - {"completed"}
            elif isinstance(raw_status, list):
                statuses = {str(s) for s in raw_status}
            else:
                statuses = {s.strip() for s in str(raw_status).split(",") if s.strip()}
            bad = statuses - set(RETRYABLE_STATUSES)
            if bad:
                self._json(
                    {
                        "ok": False,
                        "error": f"invalid status filter: {sorted(bad)}",
                        "allowed": sorted(RETRYABLE_STATUSES),
                    },
                    status=400,
                )
                return
            conn = self._wconn()
            keys = [
                (row["project"], row["task_id"])
                for row in get_all_tasks(conn, project=str(project))
                if row["status"] in statuses
            ]
        if data.get("async") and len(keys) > 20:
            # Bulk retry can outlast client timeouts; poll GET /api/jobs/<id>.
            from tqdaemon import jobs
            from tqdaemon.db import open_write_conn

            db_path = Path(self._db_path)
            key_list = list(keys)

            def _job() -> dict:
                conn = open_write_conn(db_path)
                try:
                    return retry_tasks_batch(conn, key_list)
                finally:
                    conn.close()

            try:
                job_id = jobs.submit("retry-batch", _job)
            except jobs.JobRegistryFull as exc:
                self._json({"ok": False, "error": str(exc)}, status=503)
                return
            self._audit("retry-batch", detail=f"async job {job_id} n={len(key_list)}")
            self._json({"ok": True, "job": job_id}, status=202)
            return
        result = retry_tasks_batch(self._wconn(), keys)
        if result["requeued"]:
            self._audit("retry-batch", "", "", f"n={len(result['requeued'])}")
        self._json({"ok": True, **result})

    def _task_patch(self, project: str, task_id: str) -> None:
        """P6: POST /api/tasks/<project>/<task_id>/patch — YAML field patch + upsert."""
        from tqdaemon.yaml_patch import patch_task_yaml

        data = self._read_json()
        if data is None:
            return
        updates = data.get("updates") if isinstance(data.get("updates"), dict) else data
        if not isinstance(updates, dict) or not updates:
            self._json({"ok": False, "error": "updates dict required"}, status=400)
            return
        # strip wrapper keys if the whole body was sent
        updates = {k: v for k, v in updates.items() if k != "updates"}
        # F-252: ownership gate
        own_err = self._ownership_gate(project, task_id, self._query())
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        row = get_task(self._wconn(), project, task_id)
        if row is None or not row["yaml_source"]:
            self._json({"ok": False, "error": "task not found or has no yaml_source"}, status=404)
            return
        prior_status = str(row["status"] or "")
        path = Path(row["yaml_source"])
        # F-383: registration first - a 404 used to leave the YAML already rewritten.
        proj = self._projects_ref().get(project)
        if proj is None:
            self._json({"ok": False, "error": f"project {project} not registered"}, status=404)
            return
        try:
            applied = patch_task_yaml(path, updates, task_id=task_id)
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, status=400)
            return
        except OSError as exc:
            self._json({"ok": False, "error": f"could not write {path.name}: {exc}"}, status=409)
            return
        self._audit("patch", project, task_id, ",".join(sorted(str(k) for k in updates))[:200])
        from tqdaemon.db import parse_task_yaml, upsert_task

        upsert_task(
            self._wconn(),
            parse_task_yaml(path, proj, allow_remote_notify=cfg_bool(get_config(self._wconn()), "notify_allow_remote")),
        )
        payload: dict = {"ok": True, "applied": applied}
        from tqdaemon.task_service import ENABLED_TERMINAL_STATUSES as _ENABLED_TERMINAL_STATUSES

        if prior_status == "running":
            payload["warning"] = f"{project}/{task_id} is running: the YAML is saved and applies when this run ends"
        elif updates.get("enabled") is True and prior_status in _ENABLED_TERMINAL_STATUSES:
            payload["warning"] = (
                f"{project}/{task_id} is enabled but status={prior_status} — "
                f"will not run until: tq retry {project}/{task_id}"
            )
        self._json(payload)

    def _cli_sync(self) -> None:
        """P6: POST /api/cli/sync — re-read operator_queue YAMLs (daemon is the writer).

        Body (all optional): ``{"projects": ["name", ...], "force": bool}``. Uses the daemon's
        mtime-cached ``_sync_project`` (unchanged files are not re-parsed, one commit per project);
        ``force`` re-parses everything.

        F-242: reload ``projects.yaml`` into the live registry first so a newly added
        project is syncable without waiting for the 60s ``_resync`` tick.
        """
        from tqdaemon.config import load_projects, registry_path
        from tqdaemon.yaml_sync import _sync_project

        data = self._read_json()
        if data is None:
            return
        unknown_keys = set(data) - {"projects", "force"}
        if unknown_keys:
            # F-377: MCP sent {"project": X}; the route ignored it and synced every project.
            self._json({"ok": False, "error": f"unknown field(s): {sorted(unknown_keys)}; use 'projects'"}, status=400)
            return
        wanted = data.get("projects")
        if wanted is not None and (not isinstance(wanted, list) or not all(isinstance(x, str) for x in wanted)):
            self._json({"ok": False, "error": "projects must be a list of names"}, status=400)
            return
        known = self._projects_ref()
        # Reload when projects.yaml exists so newly registered projects sync immediately.
        # Skip when absent (unit tests inject an in-memory registry without a file).
        home = Path(self._db_path).parent
        if registry_path(home).is_file():
            try:
                from tqdaemon.config import replace_registry

                replace_registry(known, load_projects(home))  # never empty while other threads read it
            except Exception as exc:  # noqa: BLE001 - keep previous registry on bad yaml
                if wanted:
                    unknown = [n for n in wanted if n not in known]
                    if unknown:
                        self._json(
                            {
                                "ok": False,
                                "error": f"projects.yaml reload failed ({exc}); unknown: {', '.join(unknown)}",
                            },
                            status=500,
                        )
                        return
        unknown = [n for n in (wanted or []) if n not in known]
        if unknown:
            self._json({"ok": False, "error": f"Unknown project(s): {', '.join(unknown)}"}, status=404)
            return
        force = bool(data.get("force"))
        conn = self._wconn()
        total_upserted = 0
        total_deleted = 0
        per: dict[str, dict[str, int]] = {}
        db_errors: list[str] = []
        for project in list(known.values()):
            if wanted and project.name not in wanted:
                continue
            if not project.queue_dir.is_dir():
                continue
            stats = _sync_project(conn, project, home=self._home, force=force)
            up = int(stats.get("upserted", 0))
            deleted = int(stats.get("deleted", 0))
            per[project.name] = {"upserted": up, "deleted": deleted}
            if stats.get("db_error"):
                db_errors.append(f"{project.name}: {stats['db_error']}")
            total_upserted += up
            total_deleted += deleted
        # F-119: report work done this call (not COUNT(*) of all tasks).
        # Keep ``total`` / flat project ints for older CLI parsers = upserted count.
        self._json(
            {
                "ok": not db_errors,
                **({"error": f"incomplete, retry: {'; '.join(db_errors)}"} if db_errors else {}),
                "total": total_upserted,
                "deleted": total_deleted,
                "projects": {name: v["upserted"] for name, v in per.items()},
                "projects_detail": per,
            }
        )

    def _cli_archive(self) -> None:
        """POST /api/cli/archive — export old finished tasks to JSONL and drop them from the queue.

        Body (all optional): ``projects`` (names), ``older_than_days`` (default 30),
        ``statuses`` (default ["completed"]), ``dry_run`` (bool),
        ``max_completed_runs`` (int; omit for no limit).
        """
        from tqdaemon.archive import DEFAULT_STATUSES, archive_tasks

        data = self._read_json()
        if data is None:
            return
        wanted = data.get("projects")
        statuses = data.get("statuses") or list(DEFAULT_STATUSES)
        max_completed_runs = data.get("max_completed_runs")
        task_glob = data.get("task_glob")
        if task_glob is not None and not isinstance(task_glob, str):
            self._json({"ok": False, "error": "task_glob must be a string"}, status=400)
            return
        try:
            days = float(data.get("older_than_days", 30))
        except (TypeError, ValueError):
            days = -1.0
        if max_completed_runs is not None:
            try:
                max_completed_runs = int(max_completed_runs)
            except (TypeError, ValueError):
                max_completed_runs = -1
        if (
            days < 0
            or (max_completed_runs is not None and max_completed_runs < 0)
            or not isinstance(statuses, list)
            or not all(isinstance(x, str) for x in statuses)
            or (wanted is not None and (not isinstance(wanted, list) or not all(isinstance(x, str) for x in wanted)))
        ):
            self._json({"ok": False, "error": "invalid projects/statuses/older_than_days"}, status=400)
            return
        known = self._projects_ref()
        unknown = [n for n in (wanted or []) if n not in known]
        if unknown:
            self._json({"ok": False, "error": f"Unknown project(s): {', '.join(unknown)}"}, status=404)
            return
        if data.get("async") and not data.get("dry_run"):
            # C7: a bulk archive can outlast any client timeout; run it as a polled job (own connection).
            from tqdaemon import jobs
            from tqdaemon.db import open_write_conn

            db_path = Path(self._db_path)
            kwargs = {
                "home": db_path.parent,
                "older_than_days": days,
                "statuses": tuple(statuses),
                "only_projects": wanted or None,
                "dry_run": False,
                "max_completed_runs": max_completed_runs,
                "task_glob": task_glob or None,
            }

            progress_box: dict[str, str] = {}

            def _job() -> dict:
                conn = open_write_conn(db_path)
                try:

                    def _progress(p: dict) -> None:
                        jid = progress_box.get("id")
                        if jid:
                            jobs.set_progress(jid, p)

                    return archive_tasks(conn, known, on_progress=_progress, **kwargs)
                finally:
                    conn.close()

            try:
                job_id = jobs.submit("archive", _job)
            except jobs.JobRegistryFull as exc:
                self._json({"ok": False, "error": str(exc)}, status=503)
                return
            progress_box["id"] = job_id
            self._audit("archive", detail=f"async job {job_id} started")
            self._json({"ok": True, "job": job_id}, status=202)
            return
        result = archive_tasks(
            self._wconn(),
            known,
            home=Path(self._db_path).parent,
            older_than_days=days,
            statuses=tuple(statuses),
            only_projects=wanted or None,
            dry_run=bool(data.get("dry_run")),
            max_completed_runs=max_completed_runs,
            task_glob=task_glob or None,
        )
        if result["archived"] and not result["dry_run"]:
            self._audit("archive", detail=f"{result['archived']} task(s)")
        self._json({"ok": True, **result})

    def _job_status(self, job_id: str) -> None:
        """GET /api/jobs/<id> — state of a background job (running | done | error).

        Empty ``job_id`` lists recent jobs (Wave G jobs panel).
        """
        from tqdaemon import jobs

        if not job_id or job_id == "/":
            self._json({"ok": True, "jobs": jobs.list_jobs()})
            return
        job = jobs.get(job_id)
        if job is None:
            self._json({"ok": False, "error": "unknown job (jobs are forgotten on daemon restart)"}, status=404)
            return
        self._json({"ok": True, **job})

    def _cli_add(self) -> None:
        """P6: POST /api/cli/add — upsert YAML text for a registered project (F-251 shared submit)."""
        from tqdaemon.submit import SubmitError, submit_yaml_to_queue

        data = self._read_json()
        if data is None:
            return
        project_name = str(data.get("project") or "")
        yaml_text = data.get("yaml_text")
        if not project_name or not isinstance(yaml_text, str) or not yaml_text.strip():
            self._json({"ok": False, "error": "project and yaml_text required"}, status=400)
            return
        proj = self._projects_ref().get(project_name)
        if proj is None:
            self._json({"ok": False, "error": f"Unknown project '{project_name}'"}, status=404)
            return
        via = (self.headers.get("X-TQ-Via") or "").strip().lower() or "api"
        operator = (self.headers.get("X-TQ-Operator") or "").strip()
        client = (self.headers.get("X-TQ-Client") or self.headers.get("User-Agent") or "").strip()
        try:
            result = submit_yaml_to_queue(
                self._wconn(),
                proj,
                yaml_text,
                filename=str(data.get("filename") or "") or None,
                client_key=data.get("client_key"),
                via=via,
                operator=operator or None,
                client=client or None,
            )
        except SubmitError as exc:
            self._json({"ok": False, "error": str(exc)}, status=exc.status)
            return
        ids = result.get("task_ids") or []
        if not result.get("deduplicated"):
            fname = Path(str(result.get("path") or "")).name
            self._audit("task_add", project_name, ",".join(ids)[:500], f"via={via} file={fname}")
        self._json(result)

    def _cli_clone(self) -> None:
        """POST /api/cli/clone — C-050: clone a task YAML with overrides (same as ``tq clone --set``)."""
        from tqdaemon.clone import clone_task_yaml
        from tqdaemon.yaml_sync import _sync_project

        data = self._read_json()
        if data is None:
            return
        project_name = str(data.get("project") or "").strip()
        task_id = str(data.get("task_id") or "").strip()
        new_id = str(data.get("new_task_id") or "").strip()
        if not project_name or not task_id or not new_id:
            self._json({"ok": False, "error": "project, task_id and new_task_id required"}, status=400)
            return
        proj = self._projects_ref().get(project_name)
        if proj is None:
            self._json({"ok": False, "error": f"Unknown project '{project_name}'"}, status=404)
            return
        overrides = data.get("overrides") if isinstance(data.get("overrides"), dict) else {}
        conn = self._wconn()
        try:
            dest = clone_task_yaml(conn, self._projects_ref(), project_name, task_id, new_id, overrides)
            _sync_project(conn, proj, home=self._home)
        except (ValueError, KeyError) as exc:
            self._json({"ok": False, "error": str(exc)}, status=400)
            return
        self._audit("task_clone", project_name, f"{task_id}->{new_id}", str(dest.name))
        self._json({"ok": True, "project": project_name, "task_id": new_id, "path": str(dest)})

    def _post_checkpoints_restore(self) -> None:
        """POST /api/checkpoints/restore — C-045: copy a checkpoint over another path in-project."""
        data = self._read_json()
        if data is None:
            return
        project_name = str(data.get("project") or "").strip()
        source = str(data.get("source") or "").strip()
        dest = str(data.get("dest") or "").strip()
        if not project_name or not source or not dest:
            self._json({"ok": False, "error": "project, source, and dest required"}, status=400)
            return
        proj = self._projects_ref().get(project_name)
        if proj is None or not getattr(proj, "root", None):
            self._json({"ok": False, "error": f"Unknown project '{project_name}'"}, status=404)
            return
        result = restore_checkpoint(Path(proj.root), source_rel=source, dest_rel=dest)
        if not result.get("ok"):
            self._json(result, status=400)
            return
        self._audit("checkpoint_restore", project_name, f"{source}->{dest}", "")
        self._json(result)

    def _retry_dead_notify(self, dead_id: int) -> None:
        """POST /api/notify/dead/<id>/retry — replay one dead-lettered webhook."""
        from tqdaemon.db import get_config
        from tqdaemon.notify import retry_dead_letter

        conn = self._wconn()
        res = retry_dead_letter(conn, dead_id, allow_remote=cfg_bool(get_config(conn), "notify_allow_remote"))
        self._json(res, status=int(res.pop("status", 200)))

    def _parse_yaml_text(self, proj, yaml_text: str, filename: str = "validate.yaml") -> tuple[list | None, str]:
        """Full task parse of *yaml_text* as if it were ``<queue_dir>/<filename>`` (tasks, "") or (None, error).

        Parsed in a temp dir so the queue watcher never sees a half-written file; *filename* keeps
        stem-derived defaults (task_id) the same as for the real file.
        """
        import tempfile

        from tqdaemon.db import get_config, parse_task_yaml_many

        allow_remote = cfg_bool(get_config(self._wconn()), "notify_allow_remote")
        with tempfile.TemporaryDirectory(prefix="tq_validate_") as td:
            tmp = Path(td) / filename
            tmp.write_text(yaml_text, encoding="utf-8")
            try:
                return parse_task_yaml_many(tmp, proj, allow_remote_notify=allow_remote), ""
            except Exception as exc:  # noqa: BLE001 - any validation error is returned to the caller
                return None, str(exc)

    def _validate_yaml(self) -> None:
        """POST /api/validate — dry-run parse of YAML text; nothing is written to the queue."""
        data = self._read_json()
        if data is None:
            return
        project_name = str(data.get("project") or "")
        yaml_text = data.get("yaml_text")
        if not project_name or not isinstance(yaml_text, str) or not yaml_text.strip():
            self._json({"ok": False, "error": "project and yaml_text required"}, status=400)
            return
        if len(yaml_text.encode("utf-8")) > 1024 * 1024:
            self._json({"ok": False, "error": "YAML too large (max 1 MiB)"}, status=413)
            return
        proj = self._projects_ref().get(project_name)
        if proj is None:
            self._json({"ok": False, "error": f"Unknown project '{project_name}'"}, status=404)
            return
        tasks, error = self._parse_yaml_text(proj, yaml_text)
        if tasks is None:
            self._json({"ok": False, "valid": False, "error": error})
            return
        self._json({"ok": True, "valid": True, "task_ids": [t.task_id for t in tasks]})

    def _task_set_priority(self, project: str, task_id: str) -> None:
        """N1: POST /api/tasks/<project>/<task_id>/priority — update task priority."""
        data = self._read_json()
        if data is None:
            return
        try:
            priority = int(data.get("priority", -1))
        except (TypeError, ValueError):
            self._json({"ok": False, "error": "priority must be an integer"}, status=400)
            return
        if not (0 <= priority <= 100):
            self._json({"ok": False, "error": "priority must be between 0 and 100"}, status=400)
            return
        own_err = self._ownership_gate(project, task_id, self._query())
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        set_task_priority(self._wconn(), project, task_id, priority)
        self._audit("priority", project, task_id, str(priority))
        self._json({"ok": True, "priority": priority})

    def _task_save_yaml(self, project: str, task_id: str) -> None:
        """W3.5: PUT /api/tasks/<project>/<task_id>/yaml — overwrite the task's YAML file."""
        import yaml as _yaml

        # F-014: cap body at 1 MiB to prevent OOM / DoS
        _MAX_YAML = 1024 * 1024
        try:
            length = int(self.headers.get("Content-Length", 0))
        except (TypeError, ValueError):
            length = -1
        if length < 0:
            self._json({"ok": False, "error": "invalid Content-Length"}, status=400)
            return
        if length > _MAX_YAML:
            self._json({"ok": False, "error": "YAML body too large (max 1 MiB)"}, status=413)
            return
        try:
            body_text = self.rfile.read(length).decode("utf-8")
        except UnicodeDecodeError:
            self._json({"ok": False, "error": "YAML body must be UTF-8"}, status=400)
            return
        # F-014: validate YAML before writing — reject malformed or non-dict documents
        try:
            parsed = _yaml.safe_load(body_text)
        except _yaml.YAMLError as exc:
            self._json({"ok": False, "error": f"Invalid YAML: {exc}"}, status=400)
            return
        if not isinstance(parsed, dict):
            self._json({"ok": False, "error": "YAML must be a mapping (dict)"}, status=400)
            return
        task = get_task(self._wconn(), project, task_id)
        if not task or not task["yaml_source"]:
            self._json({"ok": False, "error": "Task not found or no yaml_source"}, status=404)
            return
        yaml_path = Path(task["yaml_source"])
        # F-304: this rewrites the command the task will run — same ownership gate as stop/hold/priority,
        # and only for registered projects (an unregistered one cannot be validated).
        own_err = self._ownership_gate(project, task_id, self._query())
        if own_err:
            self._json({"ok": False, "error": own_err}, status=403)
            return
        # F-238: the full task parse (command, resources, deps, ...), not only "is it a mapping" — a
        # saved file the sync then rejects leaves the task stuck on invalid_yaml.
        proj = self._projects_ref().get(project)
        if proj is None:
            self._json({"ok": False, "error": f"project {project!r} is not registered"}, status=409)
            return
        tasks, error = self._parse_yaml_text(proj, body_text, yaml_path.name)
        if tasks is None:
            self._json({"ok": False, "error": f"Invalid task YAML: {error}"}, status=400)
            return
        task_ids = [t.task_id for t in tasks]
        # W3.5: mtime check — refuse to clobber a file changed on disk since the GET
        if_mtime_raw = self.headers.get("X-If-Mtime-Ns")
        if if_mtime_raw and yaml_path.is_file():
            try:
                if_mtime = int(if_mtime_raw)
                actual_mtime = yaml_path.stat().st_mtime_ns
                if actual_mtime != if_mtime:
                    self._json(
                        {"ok": False, "error": "File changed on disk since you opened it — reload and retry"},
                        status=409,
                    )
                    return
            except (ValueError, OSError):
                pass
        import hashlib

        try:
            old_text = yaml_path.read_text(encoding="utf-8") if yaml_path.is_file() else ""
        except OSError:
            old_text = ""
        try:
            atomic_write_text(yaml_path, body_text)
        except OSError as exc:
            self._json({"ok": False, "error": str(exc)}, status=500)
            return
        if old_text and old_text != body_text:
            try:  # round-4: keep the replaced text so the save can be undone
                save_previous(self._home, project, task_id, old_text)
            except OSError:
                _log.warning("could not keep the previous YAML of %s/%s", project, task_id, exc_info=True)
        digest = lambda s: hashlib.sha256(s.encode("utf-8")).hexdigest()[:12]  # noqa: E731
        self._audit(
            "task_yaml_save",
            project,
            task_id,
            f"{yaml_path.name} sha256 {digest(old_text)} -> {digest(body_text)} ({len(body_text)} bytes)",
        )
        self._json({"ok": True, "task_ids": task_ids})

    def _requester(self) -> str:
        """Who is asking, for logs: operator (if set) and client, e.g. `alice via cli (tq-cli/0.5)`."""
        op = (self.headers.get("X-TQ-Operator") or "").strip()
        via = (self.headers.get("X-TQ-Via") or "").strip() or "web"
        client = (self.headers.get("X-TQ-Client") or "").strip()
        who = f"{op} via {via}" if op else f"via {via}"
        return f"{who} ({client})" if client else who

    def _audit(
        self, action: str, project: str | None = None, target: str | None = None, detail: str | None = None
    ) -> None:
        actor = (self.headers.get("X-TQ-Operator") or "").strip() or "web"
        write_audit(self._wconn(), actor, action, project, target, detail)

    def _post_yield_master(self) -> None:
        """Hand the master lease to a standby: expire it (fenced to our holder id) on the
        write connection and back off from reclaiming for one lease period."""
        from tqdaemon.db import get_master_instance_id
        from tqdaemon.lease import yield_master_lease

        yielded = yield_master_lease(self._wconn(), get_master_instance_id())
        self._json({"ok": True, "message": "master lease yielded", "expired_row": yielded})

    def _post_health_ack(self) -> None:
        """Acknowledge current failures: health drops from red to amber until a new one."""
        from tqdaemon.health import write_ack

        operator = self.headers.get("X-TQ-Operator") or "web"
        ack_at = write_ack(Path(self._db_path).parent, operator)
        self._audit("health_ack", None, None, ack_at)
        self._json({"ok": True, "ack_at": ack_at, "health": self._get_health()})

    def _post_alert(self) -> None:
        data = self._read_json()
        if data is None:
            return
        try:
            rule = create_alert(self._wconn(), data)
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, status=400)
            return
        self._audit("alert_create", rule.get("project"), str(rule.get("id")), rule.get("name"))
        self._json({"ok": True, "rule": rule})

    def _patch_alert(self, raw_id: str) -> None:
        try:
            rule_id = int(raw_id)
        except ValueError:
            self.send_error(400)
            return
        data = self._read_json()
        if data is None:
            return
        try:
            rule = update_alert(self._wconn(), rule_id, data)
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, status=400)
            return
        if rule is None:
            self._json({"ok": False, "error": "not found"}, status=404)
            return
        self._audit("alert_update", rule.get("project"), str(rule_id), rule.get("name"))
        self._json({"ok": True, "rule": rule})

    def _delete_alert(self, raw_id: str) -> None:
        try:
            rule_id = int(raw_id)
        except ValueError:
            self.send_error(400)
            return
        if not delete_alert(self._wconn(), rule_id):
            self._json({"ok": False, "error": "not found"}, status=404)
            return
        self._audit("alert_delete", target=str(rule_id))
        self._json({"ok": True})

    def _patch_system_alert(self, key: str) -> None:
        data = self._read_json()
        if data is None:
            return
        try:
            alert = update_system_alert(self._wconn(), key, data)
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, status=400)
            return
        if alert is None:
            self._json({"ok": False, "error": "not found"}, status=404)
            return
        self._audit(
            "system_alert_update",
            target=key,
            detail=f"enabled={alert['enabled']} windows_toast={alert['windows_toast']}",
        )
        self._json({"ok": True, "alert": alert})

    def _post_token(self) -> None:
        data = self._read_json()
        if data is None:
            return
        try:
            created = create_token(
                self._wconn(),
                str(data.get("name") or ""),
                str(data.get("scope") or ""),
                data.get("projects"),
                data.get("expires_in_days"),
            )
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, status=400)
            return
        self._audit(
            "token_create",
            target=str(created["id"]),
            detail=(
                f"name={created['name']} scope={created['scope']} prefix={created['prefix']}"
                + (f" projects={','.join(created['projects'])}" if created["projects"] else "")
            ),
        )
        self._json({"ok": True, **created})

    def _post_token_rotate(self, raw_id: str) -> None:
        """POST /api/tokens/<id>/rotate - new secret, same name/scope/projects/lifetime; the old token is revoked."""
        try:
            token_id = int(raw_id)
        except ValueError:
            self.send_error(400)
            return
        fresh = rotate_token(self._wconn(), token_id)
        if fresh is None:
            self._json({"ok": False, "error": "not found or already revoked"}, status=404)
            return
        self._audit("token_rotate", target=str(token_id), detail=f"new id={fresh['id']} prefix={fresh['prefix']}")
        self._json({"ok": True, **fresh})

    def _delete_token(self, raw_id: str) -> None:
        try:
            token_id = int(raw_id)
        except ValueError:
            self.send_error(400)
            return
        if not revoke_token(self._wconn(), token_id):
            self._json({"ok": False, "error": "not found"}, status=404)
            return
        self._audit("token_revoke", target=str(token_id))
        self._json({"ok": True})
