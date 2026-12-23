"""YAML queue-definition sync: mtime-keyed parse cache and per-project DB reconcile.

Extracted from daemon.py. daemon re-exports these names for existing callers.
"""

from __future__ import annotations

import dataclasses
import os
import sqlite3
import sys
import threading
import time
import warnings
import zlib
from pathlib import Path
from typing import Any

from tqdaemon import lock_diag, spec_blocks
from tqdaemon._caches import bounds_maxsize, put_bounded
from tqdaemon._db_tasks import _upsert_task_no_commit, stamp_provenance
from tqdaemon._time import _now
from tqdaemon.config import Project, cfg_bool, db_path
from tqdaemon.db import parse_task_yaml_many
from tqdaemon.jsonutil import parse_json_list
from tqdaemon.project_rename import alias_map, canonical_dep_refs

# W4.3: mtime cache — skip re-parsing YAML files that haven't changed.
# Key: absolute path string; value:
#   (mtime_ns, YAML_PARSER_GEN, task_ids, file_bytes, enabled_flags).
# enabled_flags (F-261): parallel 0/1 tuple so a cache hit can still reconcile
# DB ``enabled`` drift (e.g. after a buggy retry flipped it) without re-parse.
# Bump YAML_PARSER_GEN when parse_task_yaml_many's field set changes so a
# deploy is not invisible until every file's mtime changes (F-077).
YAML_PARSER_GEN = 3
_yaml_mtime_cache: dict[str, tuple[int, int, tuple[str, ...] | None, int, tuple[int, ...] | None]] = {}
# O1: cap to prevent unbounded memory growth on large repos.
_YAML_CACHE_MAX = 5000
_YAML_CACHE_MAX_BYTES = 64 * 1024 * 1024
_empty_dir_warned: dict[str, int] = {}  # project -> task count when '0 YAML files' was last reported
_yaml_cache_hits = 0
_yaml_cache_misses = 0
_yaml_cache_bytes = 0
# Longest a sync keeps its write transaction open while scanning files (see _sync_project_unlocked).
_SYNC_COMMIT_SLICE_SEC = 0.25


def scan_queue_dir(queue_dir: Path) -> list[tuple[Path, os.stat_result | None]]:
    """One ``os.scandir`` of a queue dir: (path, stat) per .yaml/.yml file, sorted by lowercase name.

    On Windows the stat comes from the directory listing itself (no extra syscall per file), so an unchanged
    project costs one listing instead of two globs plus two ``stat()`` calls per file. Raises OSError when the
    directory cannot be listed (callers must not treat that as "no files").
    """
    out: list[tuple[Path, os.stat_result | None]] = []
    with os.scandir(queue_dir) as it:
        for entry in it:
            if not entry.name.lower().endswith((".yaml", ".yml")):
                continue
            try:
                if not entry.is_file():
                    continue
                st: os.stat_result | None = entry.stat()
            except OSError:
                st = None
            out.append((Path(entry.path), st))
    out.sort(key=lambda item: item[0].name.lower())
    return out


def iter_queue_files(queue_dir: Path):
    """F-061: canonical queue definition enumeration (.yaml and .yml); a missing dir yields nothing."""
    try:
        items = scan_queue_dir(queue_dir)
    except FileNotFoundError:
        return
    for path, _st in items:
        yield path


def clear_yaml_mtime_cache() -> None:
    """Test helper: drop process-local YAML parse cache."""
    global _yaml_cache_bytes, _yaml_cache_hits, _yaml_cache_misses
    _yaml_mtime_cache.clear()
    _FAILED_YAML.clear()
    _RESUME_AT.clear()
    _yaml_cache_bytes = 0
    _yaml_cache_hits = 0
    _yaml_cache_misses = 0


def yaml_cache_stats() -> dict[str, int]:
    """Return process-local YAML parse-cache counters for ``tq doctor``."""
    return {
        "entries": len(_yaml_mtime_cache),
        "bytes": _yaml_cache_bytes,
        "max_entries": _YAML_CACHE_MAX,
        "max_bytes": _YAML_CACHE_MAX_BYTES,
        "hits": _yaml_cache_hits,
        "misses": _yaml_cache_misses,
    }


def _in_queue_dir(key: str, qdir_str: str, qdir_resolved: Path, memo: dict[str, bool] | None = None) -> bool:
    """True if cache key lives directly under the queue dir (string compare first, resolve as fallback).

    ``memo`` caches the answer per parent directory: the cache holds every project's YAMLs, so
    without it each project's cleanup resolved thousands of foreign paths (minutes per tick on Windows).
    """
    # Keys are str(Path), so one separator: rpartition is ~10x cheaper than ntpath.dirname, and every project's
    # cleanup checks every key in the shared cache (207k calls, ~9 s of a 11 s full pass on 2026-12-14).
    # Fall back to dirname for a drive root ("C:\\x" -> "C:\\"), where the two differ.
    parent = key.rpartition(os.sep)[0]
    if not parent or parent.endswith(":"):
        parent = os.path.dirname(key)
    if parent == qdir_str:
        return True
    if memo is not None and parent in memo:
        return memo[parent]
    hit = Path(_resolved(parent)) == qdir_resolved
    if memo is not None:
        memo[parent] = hit
    return hit


# resolve() is a filesystem round trip (slow through junctions and on a loaded host). The per-call memo above
# only helps within one project's cleanup; this one is shared across projects and ticks, so each distinct
# directory is resolved once per _RESOLVE_TTL_SEC instead of once per project per sync pass (a 133 s tick stall,
# caught by the tick watchdog on 2026-11-16, was this loop).
_RESOLVE_TTL_SEC = 300.0
_RESOLVE_CACHE: dict[str, tuple[float, str]] = {}


def _resolved(path_str: str) -> str:
    now = time.monotonic()
    hit = _RESOLVE_CACHE.get(path_str)
    if hit is not None and now - hit[0] < _RESOLVE_TTL_SEC:
        return hit[1]
    value = str(Path(path_str).resolve())
    if len(_RESOLVE_CACHE) > 4096:
        _RESOLVE_CACHE.clear()
    _RESOLVE_CACHE[path_str] = (now, value)
    return value


# The tick and HTTP threads (/api/sync, relocate) both sync projects: serialize them so the
# module caches above and the existing-vs-scanned reconcile never interleave (audit 2026-11).
_SYNC_LOCK = threading.RLock()
# Queue dir -> listing index a deadline-stopped sync reached (see _scan_files).
_RESUME_AT: dict[str, int] = {}


def _sync_project(*args, **kwargs) -> dict:
    """Thread-safe entry point; see ``_sync_project_unlocked`` for the reconcile itself."""
    with _SYNC_LOCK:
        stats = _sync_project_unlocked(*args, **kwargs)
        home = kwargs.get("home")
        if home is not None:
            lock_diag.set_locked(home, args[1].name, stats.get("db_error"))
        return stats


_SYNC_ERRORS_SEEN: set[tuple[str, str]] = set()
# path -> mtime_ns of a YAML that failed to parse: not re-parsed (or re-warned) until the file changes.
_FAILED_YAML: dict[str, tuple[int, str]] = {}  # path -> (mtime_ns, invalid_yaml note)


def _note_sync_error(home: Path | None, project: str, what: str, hint: str) -> None:
    """One ``sync.error`` message per process and problem (a missing root would otherwise repeat every cycle)."""
    if home is None or (project, what) in _SYNC_ERRORS_SEEN:
        return
    _SYNC_ERRORS_SEEN.add((project, what))
    from tqdaemon.messages import emit

    emit(
        home,
        "sync.error",
        project,
        title=f"{project}: queue folder cannot be synced",
        summary=what,
        body=hint,
        dedupe_key=f"sync.error:{what}",
    )


def _check_broken_deps(conn, home: Path, project: str) -> None:
    """``dep.broken``: queued tasks whose depends_on / depends_on_any names a task that does not exist."""
    from tqdaemon.messages import emit

    rows = conn.execute(
        "SELECT task_id, depends_on, depends_on_any FROM tasks WHERE project = ? AND status = 'queued' AND enabled = 1",
        (project,),
    ).fetchall()
    # F-348: collect every reference first and look them up per project in chunks (it was one SELECT per reference
    # per queued task, on every sync that changed anything).
    parsed: list[tuple[Any, list[tuple[str, str, str]]]] = []
    wanted: dict[str, set[str]] = {}
    for r in rows:
        refs_of_row: list[tuple[str, str, str]] = []
        for col in ("depends_on", "depends_on_any"):
            for ref in parse_json_list(r[col]):
                proj, _, tid = str(ref).rpartition("/")
                refs_of_row.append((str(ref), proj or project, tid))
                wanted.setdefault(proj or project, set()).add(tid)
        parsed.append((r, refs_of_row))
    known: set[tuple[str, str]] = set()
    for proj, ids in wanted.items():
        id_list = sorted(ids)
        for i in range(0, len(id_list), 400):
            chunk = id_list[i : i + 400]
            marks = ",".join("?" * len(chunk))
            for found in conn.execute(
                f"SELECT task_id FROM tasks WHERE project = ? AND task_id IN ({marks})",  # noqa: S608
                (proj, *chunk),
            ):
                known.add((proj, found[0]))
    for r, refs_of_row in parsed:
        missing = [ref for ref, proj, tid in refs_of_row if (proj, tid) not in known]
        if missing:
            emit(
                home,
                "dep.broken",
                project,
                task_id=r["task_id"],
                title=f"{r['task_id']}: depends on a task that does not exist",
                summary=", ".join(missing)[:200],
                body="The task waits forever. Fix the id in depends_on or add the missing YAML.",
                dedupe_key=f"dep.broken:{r['task_id']}:{','.join(sorted(missing))}",
            )


def _emit_spec_messages(home: Path, project: str, items: list[tuple[str, str, str]]) -> None:
    """Tell the project about YAML problems (after the sync transaction committed; subscriptions decide delivery)."""
    from tqdaemon.messages import emit

    grouped: dict[tuple[str, str], list[str]] = {}
    for kind, filename, text in items:  # one message per file and kind, however many warnings it has
        grouped.setdefault((kind, filename), []).append(text)
    for (kind, filename), texts in grouped.items():
        joined = "\n".join(f"- {t}" for t in texts)
        emit(
            home,
            kind,
            project,
            title=f"{filename}: {'rejected' if kind == 'spec.invalid' else str(len(texts)) + ' warning(s)'}",
            summary=texts[0][:300],
            body=f"File: {filename}\n\n{joined[:1500]}",
            dedupe_key=f"{kind}:{filename}:{zlib.crc32(joined.encode()):08x}",
            refs=[filename],
            data={"slug": filename.rsplit(".", 1)[0]},
        )


@dataclasses.dataclass
class _Sync:
    """State of one ``_sync_project_unlocked`` pass, shared by its stages (one function per stage below)."""

    conn: Any
    project: Project
    cache: dict
    home: Path | None
    force: bool
    preserve_status: bool
    allow_remote: bool
    max_queued: int  # W4.11: max queued tasks per project (default 500); warn but do not delete
    aliases: dict  # {old project id: new} from `tq project rename`
    existing: dict[str, str]  # F-060: task_id -> status, loaded before scanning files
    existing_enabled: dict[str, int]
    admitted: int
    found: set[str] = dataclasses.field(default_factory=set)  # ids present in a YAML (never cleaned up)
    pending_msgs: list[tuple[str, str, str]] = dataclasses.field(default_factory=list)  # (kind, file, text)
    pending_cache: dict[str, tuple] = dataclasses.field(default_factory=dict)
    dirty: bool = False  # W4.3: only commit if at least one write was needed
    upserted: int = 0
    deleted: int = 0
    db_locked: str = ""  # a lock timeout: stop this pass instead of waiting again for every file


_YAML_SIZE_CAP = 512 * 1024  # W4.11: bigger files are skipped before read_text


def _keep_registered(s: _Sync, yaml_path: Path) -> None:
    """F-076: rows already registered from this path survive cleanup (a skipped/broken file is not a deleted one)."""
    for kept in s.conn.execute(
        "SELECT task_id FROM tasks WHERE project = ? AND yaml_source = ?", (s.project.name, str(yaml_path))
    ):
        s.found.add(kept["task_id"])


def _apply_cache_hit(s: _Sync, cached: tuple) -> None:
    """File unchanged since the last parse (F-040): skip the full upsert, but push drifted ``enabled`` flags.

    F-262: never re-enable an operator-paused row (status=disabled) from the cache alone. F-311: compare in Python and
    write only real drift; the disable direction mirrors the upsert's status CASE and never touches a running row.
    """
    s.found.update(cached[2])
    for tid, en in zip(cached[2], cached[4], strict=True):
        cur_en = s.existing_enabled.get(tid)
        if cur_en is None or cur_en == int(en):
            continue
        if int(en):
            if s.existing.get(tid) == "disabled":
                continue
            cur = s.conn.execute(
                "UPDATE tasks SET enabled = 1, updated_at = ? "
                "WHERE project = ? AND task_id = ? AND enabled != 1 AND status != 'disabled'",
                (_now(), s.project.name, tid),
            )
        else:
            cur = s.conn.execute(
                "UPDATE tasks SET enabled = 0, updated_at = ?, status = CASE "
                "WHEN status IN ('queued','interrupted','failed','suspended','unknown') THEN 'disabled' "
                "ELSE status END "
                "WHERE project = ? AND task_id = ? AND enabled != 0 AND status != 'running'",
                (_now(), s.project.name, tid),
            )
        if (cur.rowcount or 0) > 0:
            s.dirty = True
            s.upserted += 1


def _skip_unchanged_failure(s: _Sync, yaml_path: Path, failed: tuple[int, str]) -> None:
    """Unchanged since it last failed: already warned; keep its rows and stay quiet.

    F-313: but the scheduler overwrites block_reason, which would hide that the broken file's old definition is still
    what runs - put the note back (a no-op write when it is still there).
    """
    cur = s.conn.execute(
        "UPDATE tasks SET block_reason = ? WHERE project = ? AND yaml_source = ? "
        "AND status != 'running' AND COALESCE(block_reason, '') NOT LIKE 'invalid_yaml:%'",
        (failed[1], s.project.name, str(yaml_path)),
    )
    if (cur.rowcount or 0) > 0:
        s.dirty = True
    s.found.add(yaml_path.stem)
    _keep_registered(s, yaml_path)


def _is_spec_blocked(s: _Sync, task: Any, yaml_path: Path) -> bool:
    """True when the scan must not register this unknown task (removed by the operator, or an old untouched file)."""
    found = spec_blocks.check_new_task(
        s.conn,
        s.project.name,
        task.task_id,
        yaml_path,
        enabled=bool(task.enabled),
        semantics=task.execution_semantics,
    )
    s.dirty = True  # check_new_task may have written
    if found is None:
        return False
    reason, first_time = found
    if first_time:
        text = (
            f"{task.task_id}: not queued. The file is more than 24 h old and the task is not marked safe to repeat. "
            f"Run `tq add {yaml_path.name} --project {s.project.name}` (or edit the file) to queue it."
        )
        print(f"[queue] {_ts()} warn: {s.project.name}: {text}", file=sys.stderr)
        s.pending_msgs.append(("spec.warning", yaml_path.name, text))
    return True


def _parse_and_upsert(s: _Sync, yaml_path: Path, key: str, mtime_ns: int | None, yaml_size: int) -> None:
    """Parse one file (R10: >=1 tasks, >1 for matrix YAMLs) and upsert its tasks without committing."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        task_list = parse_task_yaml_many(yaml_path, s.project, allow_remote_notify=s.allow_remote)
    for w in caught:
        if issubclass(w.category, UserWarning):
            s.pending_msgs.append(("spec.warning", yaml_path.name, str(w.message)))
    file_skipped = False
    _FAILED_YAML.pop(key, None)
    for task in task_list:
        if s.aliases and (task.depends_on or task.depends_on_any):
            # After `tq project rename`, YAMLs written with the old id keep working.
            task = dataclasses.replace(
                task,
                depends_on=canonical_dep_refs(task.depends_on, s.aliases),
                depends_on_any=canonical_dep_refs(task.depends_on_any, s.aliases),
            )
        # F-060: mark present before cap logic so cleanup never deletes YAML-backed tasks merely because the
        # admission cap is full.
        s.found.add(task.task_id)
        genuinely_new = task.task_id not in s.existing
        old_status = s.existing.get(task.task_id)
        if genuinely_new and _is_spec_blocked(s, task, yaml_path):
            file_skipped = True  # not cached: an explicit add or an edit must be noticed by the next scan
            continue
        # F-310: only a disabled row is promoted back to queued by the upsert; a completed one keeps its status, so
        # counting it as admitted caused false "cap reached" skips and a re-parse every sync.
        re_enabled = not genuinely_new and task.enabled and old_status == "disabled"
        if s.max_queued > 0 and (genuinely_new or re_enabled) and task.enabled and s.admitted >= s.max_queued:
            print(
                f"[queue] {_ts()} warn: {s.project.name}: task {task.task_id} skipped "
                f"(max_queued_tasks_per_project={s.max_queued} reached)",
                file=sys.stderr,
            )
            file_skipped = True
            continue
        # F-308: the upsert is a no-op for a running row, so an edit made while the task runs would be lost if the
        # file were cached with its new mtime. Leave it uncached; the next sync applies it.
        if old_status == "running":
            file_skipped = True
        # Batch: execute without committing; commit once after the loop.
        _upsert_task_no_commit(s.conn, task)
        kept = s.preserve_status and old_status is not None and old_status != "running"
        if kept:
            # F-389: keep `enabled` together with the status - restoring only the status left
            # disabled+enabled=1 / queued+enabled=0 rows behind.
            s.conn.execute(
                "UPDATE tasks SET status = ?, enabled = ? WHERE project = ? AND task_id = ?",
                (old_status, s.existing_enabled.get(task.task_id, 1), s.project.name, task.task_id),
            )
        # F-218: the file parses again - drop a stale parse-error annotation.
        s.conn.execute(
            "UPDATE tasks SET block_reason = NULL "
            "WHERE project = ? AND task_id = ? AND block_reason LIKE 'invalid_yaml:%'",
            (s.project.name, task.task_id),
        )
        s.upserted += 1
        if genuinely_new:
            stamp_provenance(s.conn, s.project.name, [task.task_id], "yaml", commit=False)
        s.dirty = True
        if (genuinely_new or re_enabled) and task.enabled and not kept:  # F-389: kept rows were not admitted
            s.admitted += 1
            s.existing[task.task_id] = "queued"
    # Only remember the file once every task was upserted (and, later, the batch committed); a failed/skipped upsert
    # must be retried on the next sync.
    if mtime_ns is not None and not file_skipped:
        # F-235/F-261: cache ids + enabled flags only - never pin QueueTask objects.
        s.pending_cache[key] = (
            mtime_ns,
            YAML_PARSER_GEN,
            tuple(t.task_id for t in task_list),
            int(yaml_size),
            tuple(1 if t.enabled else 0 for t in task_list),
        )


def _note_db_error(s: _Sync, yaml_path: Path, exc: sqlite3.Error) -> None:
    """F-309: a database problem ("database is locked") is not a bad file. No spec.invalid message, no invalid_yaml
    note and no warn-once pin: keep this file's rows and let the next sync retry it."""
    print(
        f"[queue] {_ts()} warn: {s.project.name}: database error while syncing {yaml_path.name}: {exc}"
        f" [{getattr(exc, 'sqlite_errorname', '')}] (will retry)",
        file=sys.stderr,
    )
    if isinstance(exc, sqlite3.OperationalError) and ("locked" in str(exc) or "busy" in str(exc)):
        s.db_locked = str(exc)
        if s.home is not None:
            lock_diag.report_lock(db_path(s.home))
    if not s.dirty and s.conn.in_transaction:
        # A write that failed on a lock leaves a deferred transaction open. Once it reads, its snapshot goes stale
        # and every later write on this connection fails at once (SQLITE_BUSY_SNAPSHOT), and the pinned snapshot
        # stops WAL checkpoints. Nothing of ours is pending (not dirty), so roll back.
        try:
            s.conn.rollback()
        except sqlite3.Error:
            pass
    s.found.add(yaml_path.stem)
    try:
        _keep_registered(s, yaml_path)
    except sqlite3.Error:
        pass


def _note_invalid_file(s: _Sync, yaml_path: Path, exc: Exception) -> None:
    """A bad YAML file is disabled (or annotated), not the whole sync."""
    s.pending_msgs.append(("spec.invalid", yaml_path.name, str(exc)))
    try:
        put_bounded(
            _FAILED_YAML,
            str(yaml_path),
            (yaml_path.stat().st_mtime_ns, f"invalid_yaml: {exc} in {yaml_path.name}"),
            maxsize=bounds_maxsize("tqdaemon.yaml_sync", "_FAILED_YAML"),
        )
    except OSError:
        pass
    print(f"[queue] {_ts()} warn: {s.project.name}: failed to parse {yaml_path.name}: {exc}", file=sys.stderr)
    # I-14: surface the parse error in tq list / the UI.
    try:
        stem = yaml_path.stem
        msg = f"invalid_yaml: {exc} in {yaml_path.name}"
        # F-218: rows already registered from this file keep their status (a completed task flipped to disabled
        # would be re-queued, i.e. re-run, once the file parses again); only annotate them. A sentinel row is
        # inserted only for a file that never parsed.
        cur = s.conn.execute(
            "UPDATE tasks SET block_reason = ?, updated_at = ? "
            "WHERE project = ? AND (yaml_source = ? OR task_id = ?) AND status != 'running'",
            (msg, _now(), s.project.name, str(yaml_path), stem),
        )
        known = s.conn.execute(
            "SELECT 1 FROM tasks WHERE project = ? AND (yaml_source = ? OR task_id = ?) LIMIT 1",
            (s.project.name, str(yaml_path), stem),
        ).fetchone()
        if known is None:
            s.conn.execute(
                "INSERT INTO tasks (project, task_id, status, enabled, block_reason, "
                "command, enqueued_at, updated_at) VALUES (?, ?, 'disabled', 0, ?, '', ?, ?)",
                (s.project.name, stem, msg, _now(), _now()),
            )
        s.dirty = s.dirty or known is None or (cur.rowcount or 0) > 0
        s.found.add(stem)
        # Keep every task already registered from this file (matrix / multi-doc ids differ from the stem), or
        # delete-missing cleanup wipes them and their history on a half-saved edit.
        _keep_registered(s, yaml_path)
    except Exception as exc2:  # noqa: BLE001 - a failed sentinel write must roll back, whatever the cause
        # A failed DML leaves the implicit transaction open, holding the write lock and starving every HTTP write.
        if not s.dirty:
            s.conn.rollback()
        print(
            f"[queue] {_ts()} warn: could not upsert disabled sentinel for {yaml_path.name}: {exc2}",
            file=sys.stderr,
        )


def _sync_one_file(s: _Sync, yaml_path: Path, st: os.stat_result | None = None) -> None:
    """Reconcile one YAML file: skip it (oversized / unchanged / unchanged failure) or parse and upsert it.

    ``st`` is the stat from the directory listing (scan_queue_dir); without it the file is stat'ed once here.
    """
    global _yaml_cache_hits, _yaml_cache_misses
    try:
        if st is None:
            try:
                st = yaml_path.stat()
            except OSError:
                st = None
        yaml_size = st.st_size if st is not None else 0
        if yaml_size > _YAML_SIZE_CAP:
            print(
                f"[queue] {_ts()} warn: {s.project.name}: skipping {yaml_path.name} "
                f"({yaml_size // 1024} KiB > {_YAML_SIZE_CAP // 1024} KiB cap)",
                file=sys.stderr,
            )
            _keep_registered(s, yaml_path)  # F-076: not parsed, but its rows must survive cleanup
            return
        # W4.3: skip re-parsing files that haven't changed since last sync.
        key = str(yaml_path)
        mtime_ns = st.st_mtime_ns if st is not None else None
        failed = _FAILED_YAML.get(key)
        if not s.force and mtime_ns is not None and failed is not None and failed[0] == mtime_ns:
            _skip_unchanged_failure(s, yaml_path, failed)
            return
        cached = s.cache.get(key)
        if (
            not s.force
            and mtime_ns is not None
            and cached is not None
            and len(cached) >= 5
            and cached[0] == mtime_ns
            and cached[1] == YAML_PARSER_GEN
            and cached[2] is not None
            and cached[4] is not None
        ):
            _yaml_cache_hits += 1
            _apply_cache_hit(s, cached)
            return
        _yaml_cache_misses += 1
        _parse_and_upsert(s, yaml_path, key, mtime_ns, yaml_size)
    except sqlite3.Error as exc:
        _note_db_error(s, yaml_path, exc)
    except Exception as exc:  # noqa: BLE001 - a bad YAML file is disabled, not the whole sync
        if not yaml_path.exists():
            # Deleted between listing and reading: treat it as removed (not in s.found, so its rows go with the
            # deleted-file cleanup), not as an invalid spec.
            return
        if _still_being_written(yaml_path):
            # A writer is mid-save (empty or truncated YAML): no spec.invalid message and no failure pin.
            # Its final write fires the watcher again, and the next full sync re-reads it regardless.
            print(
                f"[queue] {_ts()} info: {s.project.name}: {yaml_path.name} is being written; will re-read",
                file=sys.stderr,
            )
            s.found.add(yaml_path.stem)
            _keep_registered(s, yaml_path)
            return
        _note_invalid_file(s, yaml_path, exc)


WRITE_SETTLE_SEC = 2.0


def _warn_empty_dir(project: str, n_tasks: int) -> None:
    """Say once per change, not on every sync, that a queue folder came back empty."""
    if _empty_dir_warned.get(project) == n_tasks:
        return
    _empty_dir_warned[project] = n_tasks
    print(
        f"[queue] {_ts()} warn: {project}: 0 YAML files found but "
        f"{n_tasks} task(s) in DB — skipping cleanup (transient empty dir?)",
        file=sys.stderr,
        flush=True,
    )


def _still_being_written(yaml_path: Path) -> bool:
    """True when the file changed within WRITE_SETTLE_SEC: a parse failure then is likely a half-written save."""
    try:
        # abs(): a file time a few ms ahead of the clock is a write happening now, not an old file.
        return abs(time.time() - yaml_path.stat().st_mtime) < WRITE_SETTLE_SEC
    except OSError:
        return False


def _log_cap_summary(s: _Sync) -> None:
    """W4.11: summary if the cap was hit - re-query for an accurate post-loop count."""
    if s.max_queued <= 0:
        return
    count = s.conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE project = ? AND status NOT IN ('disabled', 'completed')",
        (s.project.name,),
    ).fetchone()[0]
    if count >= s.max_queued:
        print(
            f"[queue] {_ts()} info: {s.project.name}: {count} tasks admitted "
            f"(cap max_queued_tasks_per_project={s.max_queued}).",
            file=sys.stderr,
        )


def _commit_batch(s: _Sync) -> None:
    """W4.3: one commit for all upserts accumulated while scanning files.

    Commit whenever a transaction is open, not only when rows changed: an UPDATE that matches nothing still takes the
    write lock, and left open it locks every other writer out (2026-12-08: any project with a broken YAML).
    """
    if not (s.dirty or s.conn.in_transaction):
        return
    try:
        s.conn.commit()
    except sqlite3.Error as exc:
        # F-158: roll back so the connection is not left holding a failed txn that blocks later HTTP writers.
        try:
            s.conn.rollback()
        except sqlite3.Error:
            pass
        s.pending_cache.clear()
        print(f"[queue] {_ts()} warn: {s.project.name}: batch upsert commit failed: {exc}", file=sys.stderr)


def _maybe_end_slice(s: _Sync, slice_start: float) -> float:
    """Commit the scan so far once it has held the write lock for ``_SYNC_COMMIT_SLICE_SEC``; return the slice start.

    A cold cache (every daemon start) re-parses every file; one transaction over the whole folder held the write
    lock for minutes on a slow disk and every HTTP write failed "database is locked" (2026-12-09). Relocate
    (``preserve_status``) keeps its single transaction on purpose.
    """
    if s.preserve_status or time.monotonic() - slice_start <= _SYNC_COMMIT_SLICE_SEC:
        return slice_start
    if s.conn.in_transaction:
        _commit_batch(s)
        _store_pending_cache(s)
        s.pending_cache.clear()
    return time.monotonic()


def _store_pending_cache(s: _Sync) -> None:
    """Remember the files that were upserted and committed; evict the oldest past the entry / byte budget."""
    global _yaml_cache_bytes
    cache = s.cache
    for k, v in s.pending_cache.items():
        old = cache.pop(k, None)
        if cache is _yaml_mtime_cache and old is not None:
            _yaml_cache_bytes -= int(old[3]) if len(old) >= 4 else 0
        cache[k] = v
        if cache is _yaml_mtime_cache:
            _yaml_cache_bytes += int(v[3])
        while len(cache) > _YAML_CACHE_MAX or (
            cache is _yaml_mtime_cache and _yaml_cache_bytes > _YAML_CACHE_MAX_BYTES
        ):
            evicted = cache.pop(next(iter(cache)))
            if cache is _yaml_mtime_cache:
                _yaml_cache_bytes -= int(evicted[3]) if len(evicted) >= 4 else 0


def _forget_gone_cache_entries(s: _Sync, yaml_paths: list[Path], *, purge_failed: bool) -> None:
    """F-070: drop cache entries for paths no longer present under this queue_dir (and, F-313, broken-file memory)."""
    global _yaml_cache_bytes
    live_keys = {str(p) for p in yaml_paths}
    qdir_str = str(s.project.queue_dir)
    qdir_resolved = Path(_resolved(qdir_str))  # F-349: the TTL cache, not a syscall per sync
    dir_memo: dict[str, bool] = {}
    for k in list(s.cache):
        try:
            if k not in live_keys and _in_queue_dir(k, qdir_str, qdir_resolved, dir_memo):
                old = s.cache.pop(k, None)
                if s.cache is _yaml_mtime_cache and old is not None:
                    _yaml_cache_bytes -= int(old[3]) if len(old) >= 4 else 0
        except (OSError, TypeError, ValueError):
            continue
    if purge_failed:
        # F-313: forget broken files that no longer exist (deleted or renamed), so the dict cannot grow forever.
        for k in list(_FAILED_YAML):
            try:
                if k not in live_keys and _in_queue_dir(k, qdir_str, qdir_resolved, dir_memo):
                    _FAILED_YAML.pop(k, None)
            except (OSError, TypeError, ValueError):
                continue


def _unregister_missing(s: _Sync) -> None:
    """Clean up tasks in the database that no longer have YAML files.

    A transient SQLite lock here must never crash the daemon (it did: one "database is locked" in this DELETE killed
    the whole process, orphaning every running task's monitoring).
    """
    try:
        db_tasks = s.conn.execute("SELECT task_id, status FROM tasks WHERE project = ?", (s.project.name,)).fetchall()
        deleted_any = False
        for row in db_tasks:
            tid = row["task_id"]
            if tid in s.found or row["status"] == "running":
                continue
            # F-312: re-check the status in the DELETE itself; a worker may have claimed the task since the SELECT
            # above, and its runs must only go with a row that actually went.
            gone = s.conn.execute(
                "DELETE FROM tasks WHERE project = ? AND task_id = ? AND status != 'running'",
                (s.project.name, tid),
            ).rowcount
            if not gone:
                continue
            s.conn.execute("DELETE FROM runs WHERE project = ? AND task_id = ?", (s.project.name, tid))
            deleted_any = True
            s.deleted += 1
            print(f"[queue] {_ts()} unregistered old task: {s.project.name}/{tid}", flush=True)
        if deleted_any or s.conn.in_transaction:  # a DELETE that matched nothing also holds the write lock
            s.conn.commit()
    except sqlite3.Error as exc:
        # F-312: never leave a half-done delete (task row gone, its runs orphaned) for a later commit to keep.
        try:
            s.conn.rollback()
        except sqlite3.Error:
            pass
        print(
            f"[queue] {_ts()} warn: {s.project.name}: sync cleanup failed (will retry next sync): {exc}",
            file=sys.stderr,
        )


def _end_locked_pass(s: _Sync) -> dict:
    """Each further file would wait the full busy timeout while _SYNC_LOCK blocks submits. Keep what was done,
    clean up nothing (the scan is incomplete); the next sync retries."""
    _commit_batch(s)
    _store_pending_cache(s)
    return {"upserted": s.upserted, "deleted": 0, "db_error": s.db_locked}


def _scan_files(s: _Sync, listing: list[tuple[Path, os.stat_result | None]], deadline: float | None) -> bool:
    """Sync each listed file; True when ``deadline`` stopped the loop before the end of the listing.

    A stopped call records its position, and the next one may only stop past it, so every call gets further even
    when files are never cache hits (over the queued cap, broken) or the deadline has already passed.
    """
    slice_start = time.monotonic()
    key = str(s.project.queue_dir)
    floor = _RESUME_AT.pop(key, 0)
    for i, (yaml_path, st) in enumerate(listing):
        _sync_one_file(s, yaml_path, st)
        if s.db_locked:
            return False
        slice_start = _maybe_end_slice(s, slice_start)
        if deadline is not None and not s.preserve_status and i >= floor and time.monotonic() >= deadline:
            if i + 1 < len(listing):
                put_bounded(_RESUME_AT, key, i + 1, maxsize=bounds_maxsize("tqdaemon.yaml_sync", "_RESUME_AT"))
                return True
    return False


def _end_partial_pass(s: _Sync) -> dict:
    """Keep what a deadline-stopped pass read; no cleanup, since the listing was not finished."""
    _commit_batch(s)
    if s.pending_msgs and s.home is not None:
        _emit_spec_messages(s.home, s.project.name, s.pending_msgs)
    _store_pending_cache(s)
    return {"upserted": s.upserted, "deleted": 0, "partial": True}


def _sync_project_unlocked(
    conn,
    project: Project,
    *,
    cache: dict | None = None,
    home: Path | None = None,
    force: bool = False,
    delete_missing: bool = True,
    preserve_status: bool = False,
    deadline: float | None = None,
) -> dict[str, Any]:
    """Reconcile one project's YAMLs into the DB. ``force`` ignores the mtime cache (re-parse all).
    ``delete_missing=False`` never unregisters tasks whose YAML is absent; ``preserve_status=True`` keeps every
    existing row's status (definition fields still update). Relocate uses both: moving a folder must not re-queue
    finished tasks whose YAML still says ``enabled: true``, and the status is kept inside the same transaction so
    the scheduler never sees the intermediate state.

    Stages: guard the folder, load what the DB already has, scan each file (`_sync_one_file`), commit once, emit
    messages, remember parsed files, unregister vanished tasks, forget vanished files.
    ``deadline`` (monotonic) stops the file loop: what was read is kept, cleanup skipped, ``"partial": True``
    returned; the next call re-walks the folder with cache hits, so a cold folder is read over several ticks.
    Returns ``{"upserted": n, "deleted": m}`` for this call (F-119 metrics).
    """
    empty = {"upserted": 0, "deleted": 0}
    if cache is None:
        cache = _yaml_mtime_cache
    # W6.18: warn and skip if project root is missing (was silently swallowed by queue_dir check).
    if not project.root.exists():
        print(
            f"[queue] {_ts()} warn: {project.name}: root directory missing ({project.root}) — skipping",
            file=sys.stderr,
        )
        _note_sync_error(
            home,
            project.name,
            f"root directory missing: {project.root}",
            "Fix `root:` in projects.yaml or run `tq relocate <project> <new_root>`.",
        )
        return empty
    if not project.queue_dir.is_dir():
        return empty
    from tqdaemon.db import get_config

    cfg = get_config(conn)
    # F-060: presence vs admission - load existing IDs before scanning files.
    rows = conn.execute("SELECT task_id, status, enabled FROM tasks WHERE project = ?", (project.name,)).fetchall()
    existing = {r["task_id"]: r["status"] for r in rows}
    s = _Sync(
        conn=conn,
        project=project,
        cache=cache,
        home=home,
        force=force,
        preserve_status=preserve_status,
        allow_remote=cfg_bool(cfg, "notify_allow_remote"),
        max_queued=int(cfg.get("max_queued_tasks_per_project", 500)),
        aliases=alias_map(conn),
        existing=existing,
        existing_enabled={r["task_id"]: int(r["enabled"] or 0) for r in rows},
        admitted=sum(1 for status in existing.values() if status not in ("disabled", "completed")),
    )

    # F-079: materialize the listing first. Path.glob on a vanished dir returns [] (no OSError); if we then DELETE
    # every missing task_id we wipe the project.
    try:
        listing = scan_queue_dir(project.queue_dir)
    except OSError as exc:
        print(
            f"[queue] {_ts()} warn: {project.name}: queue dir listing failed ({exc}) — skipping sync cleanup",
            file=sys.stderr,
        )
        return empty
    if not project.queue_dir.is_dir():
        print(
            f"[queue] {_ts()} warn: {project.name}: queue dir vanished during listing "
            f"({project.queue_dir}) — skipping sync cleanup",
            file=sys.stderr,
        )
        return empty
    yaml_paths = [path for path, _st in listing]
    partial = _scan_files(s, listing, deadline)
    if s.db_locked:
        return _end_locked_pass(s)
    if partial:
        return _end_partial_pass(s)
    _log_cap_summary(s)
    _commit_batch(s)
    if s.pending_msgs and home is not None:
        _emit_spec_messages(home, project.name, s.pending_msgs)
    if s.dirty and home is not None:
        _check_broken_deps(conn, home, project.name)
    _store_pending_cache(s)

    # F-079: only DELETE when enumeration succeeded and the dir is still present. Guard: if the project had tasks
    # before and now zero YAMLs were found, the queue dir may be temporarily empty (network mount, transient FS
    # hiccup). Skip cleanup in that case rather than wiping every task.
    if not s.found and s.existing:
        _warn_empty_dir(project.name, len(s.existing))
        _forget_gone_cache_entries(s, yaml_paths, purge_failed=False)  # still evict paths that are gone (F-070 partial)
        return {"upserted": s.upserted, "deleted": 0}
    _empty_dir_warned.pop(project.name, None)
    if delete_missing and project.queue_dir.is_dir():
        _unregister_missing(s)
    if project.queue_dir.is_dir():
        _forget_gone_cache_entries(s, yaml_paths, purge_failed=True)
    return {"upserted": s.upserted, "deleted": s.deleted}


from tqdaemon._time import _ts
