"""F-251: shared YAML submit (HTTP / MCP / CLI offline)."""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Any

from tqdaemon import spec_blocks, submit_keys
from tqdaemon.config import cfg_bool
from tqdaemon.yaml_sync import _SYNC_LOCK


def _file_bytes(text: str, previous: bytes | None) -> bytes:
    """What to write: the text as given, in the line endings the file already has (its bytes when unchanged).

    Text mode turned every LF into CRLF on Windows, so a submitted, tracked YAML made its repository dirty.
    """
    crlf = b"\r\n" in previous if previous is not None else "\r\n" in text
    data = text.replace("\r\n", "\n").encode("utf-8")
    if previous is not None and previous.replace(b"\r\n", b"\n") == data:
        return previous
    return data.replace(b"\n", b"\r\n") if crlf else data


class SubmitError(Exception):
    """Validation / size / project errors with optional HTTP status."""

    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def submit_yaml_to_queue(
    conn: Any,
    proj: Any,
    yaml_text: str,
    *,
    filename: str | None = None,
    client_key: str | None = None,
    via: str = "api",
    operator: str | None = None,
    client: str | None = None,
    max_bytes: int = 1024 * 1024,
) -> dict[str, Any]:
    """Validate YAML, write into ``proj.queue_dir``, upsert tasks.

    Returns ``{ok, task_ids, path, ...}``. Raises ``SubmitError`` on failure.
    Commits its own transactions (the key claim, then tasks + key completion together).
    """
    from tqdaemon._db_tasks import _upsert_task_no_commit
    from tqdaemon.db import get_config, parse_task_yaml_many, stamp_provenance

    if not isinstance(yaml_text, str) or not yaml_text.strip():
        raise SubmitError("project and yaml_text required")
    if len(yaml_text.encode("utf-8")) > max_bytes:
        raise SubmitError("YAML too large (max 1 MiB)", status=413)

    explicit_name = (filename or "").strip()
    if explicit_name:
        fname = Path(explicit_name).name
        if not fname.endswith((".yaml", ".yml")):
            fname = fname + ".yaml"
        if ".." in fname or "/" in fname or "\\" in fname:
            raise SubmitError("invalid filename")
    else:
        fname = f"submitted_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.yaml"

    cfg = get_config(conn)
    allow_remote = cfg_bool(cfg, "notify_allow_remote")
    project_name = proj.name

    if client_key is not None:
        bad = submit_keys.key_error(client_key)
        if bad:
            raise SubmitError(bad)
        try:
            earlier = submit_keys.claim(
                conn,
                project_name,
                client_key,
                submit_keys.body_hash(yaml_text, explicit_name),
                ttl_sec=float(cfg.get("submit_key_ttl_sec", submit_keys.DEFAULT_TTL_SEC)),
            )
        except submit_keys.SubmitKeyConflict as exc:
            raise SubmitError(str(exc), status=409) from exc
        if earlier is not None:
            return {
                "ok": True,
                "task_ids": earlier["task_ids"],
                "path": earlier["path"],
                "deduplicated": True,
            }

    dest = proj.queue_dir / fname
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{fname}.{uuid.uuid4().hex[:8]}.tmp")

    def _give_up(exc: Exception) -> SubmitError:
        tmp.unlink(missing_ok=True)
        if client_key is not None:
            submit_keys.release(conn, project_name, client_key)
        return exc if isinstance(exc, SubmitError) else SubmitError(str(exc))

    try:
        previous = dest.read_bytes() if dest.is_file() else None
        tmp.write_bytes(_file_bytes(yaml_text, previous))
        probe = parse_task_yaml_many(tmp, proj, allow_remote_notify=allow_remote)
        _check_queue_cap(conn, cfg, project_name, [t.task_id for t in probe])
    except Exception as exc:
        raise _give_up(exc) from exc

    # F-321: write the file, then register every task in ONE transaction. If anything fails after the file was
    # replaced, put the previous file back (or remove the new one) and release the key: before, a matrix YAML
    # landed half-registered and a retry after the stale-key window wrote a second, auto-named file.

    ids: list[str] = []
    # F-393: hold the sync lock so the tick's YAML sync cannot parse and commit the new file before this
    # transaction decides; a failed submit used to leave those rows behind until the next sync deleted them.
    with _SYNC_LOCK:
        try:
            os.replace(tmp, dest)
            tasks = parse_task_yaml_many(dest, proj, allow_remote_notify=allow_remote)
            for task in tasks:
                spec_blocks.unblock(conn, task.project, task.task_id)  # explicit submit wins over a hold
                _upsert_task_no_commit(conn, task)
                ids.append(task.task_id)
            stamp_provenance(conn, project_name, ids, via, operator, client, commit=False)
            if client_key is not None:
                # F-393: the key completes in the same transaction - a failure after the commit used to leave it
                # pending, and a retry after the stale window wrote a second, auto-named file.
                submit_keys.complete(conn, project_name, client_key, ids, str(dest), commit=False)
            conn.commit()
        except Exception as exc:
            conn.rollback()
            if previous is None:
                dest.unlink(missing_ok=True)
            else:
                dest.write_bytes(previous)
            raise _give_up(exc) from exc
    return {"ok": True, "task_ids": ids, "path": str(dest)}


def _check_queue_cap(conn: Any, cfg: dict, project: str, new_ids: list[str]) -> None:
    """F-321: submit honours ``max_queued_tasks_per_project`` like the YAML sync (it used to bypass it)."""
    cap = int(cfg.get("max_queued_tasks_per_project", 500) or 0)
    if cap <= 0:
        return
    rows = conn.execute("SELECT task_id, status FROM tasks WHERE project = ?", (project,)).fetchall()
    known = {r["task_id"] for r in rows}
    admitted = sum(1 for r in rows if r["status"] not in ("disabled", "completed"))
    fresh = sum(1 for tid in new_ids if tid not in known)
    if admitted + fresh > cap:
        raise SubmitError(
            f"{project}: max_queued_tasks_per_project={cap} would be exceeded ({admitted} admitted, {fresh} new)",
            status=409,
        )
