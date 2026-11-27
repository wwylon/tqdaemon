"""F-240: rewrite project root + yaml_source after a folder move."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from tqdaemon.config import Project, load_projects, registry_path


def set_project_root(home: Path, name: str, new_root: Path) -> Path:
    """Rewrite ``root:`` for ``name`` in projects.yaml. Returns the previous root.

    Surgical line edit (preserves comments / other keys). Raises ``KeyError`` if
    the project is missing, ``ValueError`` if the file is malformed.
    """
    path = registry_path(home)
    if not path.is_file():
        raise KeyError(f"projects.yaml missing; cannot relocate {name}")
    text = path.read_text(encoding="utf-8")
    # Prefer root as the first key under the project; else any ``root:`` in the block.
    patterns = (
        re.compile(rf"^(  {re.escape(name)}:\s*\n\s+root:\s*)(.+)$", re.MULTILINE),
        re.compile(
            rf"(^  {re.escape(name)}:\s*\n(?:    .+\n)*?    root:\s*)(.+)$",
            re.MULTILINE,
        ),
    )
    m = None
    used = None
    for pat in patterns:
        m = pat.search(text)
        if m is not None:
            used = pat
            break
    if m is None or used is None:
        raise KeyError(f"project {name!r} not found in projects.yaml (or has no root:)")
    old_root = Path(m.group(2).strip().strip("\"'"))
    # Lambda (not a backslash repl string): Windows paths like ``D:\Users`` would
    # otherwise be parsed as re escapes (``\U``).
    repl = m.group(1) + str(new_root)
    _atomic_write(path, used.sub(lambda _m: repl, text, count=1))
    return old_root


def _atomic_write(path: Path, text: str) -> None:
    """F-316: write via a temp file + replace so a crash never leaves a half-written projects.yaml."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def backup_queue_db(home: Path) -> Path:
    """Copy ``queue.db`` to ``queue.db.bak-<utc>`` next to it. Returns the backup path."""
    src = home / "queue.db"
    if not src.is_file():
        raise FileNotFoundError(f"no queue.db under {home}")
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dest = home / f"queue.db.bak-{stamp}"
    # F-317: queue.db runs in WAL mode, so a file copy misses commits still in queue.db-wal. VACUUM INTO writes a
    # consistent snapshot (WAL content included) through a read-only connection.
    from tqdaemon.db import open_ro

    try:
        ro = open_ro(src, timeout=30.0)
        try:
            ro.execute("VACUUM INTO ?", (str(dest),))
        finally:
            ro.close()
    except sqlite3.Error:
        dest.unlink(missing_ok=True)
        shutil.copy2(src, dest)
        wal = src.with_name(src.name + "-wal")
        if wal.is_file():
            shutil.copy2(wal, dest.with_name(dest.name + "-wal"))
    return dest


def slash_forms(path: Path | str) -> list[str]:
    """The same path spelled as given, with forward slashes and with backslashes (parallel lists for old/new).

    Shared by relocate (``yaml_source`` prefixes) and rename (log folders), which used to carry one copy each.
    """
    raw = str(path)
    return [raw, raw.replace("\\", "/"), raw.replace("/", "\\")]


def _prefix_variants(root: Path) -> list[str]:
    out: list[str] = []
    for s in slash_forms(root):
        if s and s not in out:
            out.append(s)
    try:
        for s in slash_forms(root.resolve()):
            if s and s not in out:
                out.append(s)
    except OSError:
        pass
    # Longest first so a nested prefix is not partially replaced.
    out.sort(key=len, reverse=True)
    return out


def _under(src: str, old: str) -> bool:
    """True when ``src`` is ``old`` or a path below it (case-insensitive on Windows, either slash)."""
    if src == old or src.startswith((old + "/", old + "\\")):
        return True
    if os.name == "nt":
        s, o = os.path.normcase(src), os.path.normcase(old)
        return s == o or s.startswith(o + "\\")
    return False


def rewrite_yaml_source_prefix(
    conn: sqlite3.Connection, old_root: Path, new_root: Path, project: str | None = None, *, commit: bool = True
) -> int:
    """Rewrite ``tasks.yaml_source`` paths that live under ``old_root``. Returns rows updated.

    F-316: with ``project`` only that project's rows are touched; a different project whose folder is nested
    under ``old_root`` keeps its paths (its own root did not move).
    """
    new_s = str(new_root)
    new_slash = new_s.replace("\\", "/")
    new_back = new_s.replace("/", "\\")
    updated = 0
    if project is None:
        rows = conn.execute("SELECT project, task_id, yaml_source FROM tasks WHERE yaml_source != ''").fetchall()
    else:
        rows = conn.execute(
            "SELECT project, task_id, yaml_source FROM tasks WHERE yaml_source != '' AND project = ?", (project,)
        ).fetchall()
    for row in rows:
        src = row["yaml_source"]
        if not src:
            continue
        new_src = None
        for old in _prefix_variants(old_root):
            if _under(src, old):
                rest = src[len(old) :]
                if "/" in src and "\\" not in src:
                    base = new_slash
                elif "\\" in src:
                    base = new_back
                else:
                    base = new_s
                new_src = base + rest
                break
        if new_src is None or new_src == src:
            continue
        conn.execute(
            "UPDATE tasks SET yaml_source = ? WHERE project = ? AND task_id = ?",
            (new_src, row["project"], row["task_id"]),
        )
        updated += 1
    if updated and commit:
        conn.commit()
    return updated


def status_histogram(conn: sqlite3.Connection, project: str) -> dict[str, int]:
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM tasks WHERE project = ? GROUP BY status",
        (project,),
    ).fetchall()
    return {str(r["status"]): int(r["n"]) for r in rows}


def sync_after_relocate(conn: sqlite3.Connection, project: Project, *, home: Path) -> dict:
    """Re-sync a moved project without losing history or re-queuing finished jobs (F-314).

    One transaction under the sync lock: never deletes rows for missing YAMLs, and every existing row keeps its
    status even if its YAML still says ``enabled: true``. (An earlier version restored statuses in a second
    pass; the scheduler could claim a re-queued row in between.)
    """
    from tqdaemon.yaml_sync import _sync_project

    return _sync_project(conn, project, home=home, force=True, delete_missing=False, preserve_status=True)


def relocate_with_conn(
    home: Path,
    conn: sqlite3.Connection,
    name: str,
    new_root: str,
    *,
    projects: dict,
    queue_watches: Any = None,
    replace_registry: Any = None,
) -> dict:
    """The daemon's relocate: release the folder watch, rewrite root + yaml_source, reload, re-watch, sync, compare.

    Every exit restores the watch (F-315): a refused or failed relocate used to leave the project on 60 s polling
    until the next daemon restart.
    """
    n_run = count_running(conn, name)
    if n_run:
        return {"ok": False, "error": f"{n_run} task(s) running in {name}; stop them first"}

    def rewatch() -> None:
        if queue_watches is not None:
            queue_watches.clear_release(name)
            queue_watches.update(projects)

    if queue_watches is not None:
        queue_watches.release(name, projects)
    try:
        summary = relocate_project_files(home, conn, name, Path(new_root))
    except (KeyError, ValueError, FileNotFoundError, OSError) as exc:
        rewatch()
        return {"ok": False, "error": str(exc)}
    summary.pop("project_obj", None)
    try:
        fresh = load_projects(home)
        if replace_registry is not None:
            replace_registry(projects, fresh)
    except Exception as exc:  # noqa: BLE001 - keep the previous registry on a bad projects.yaml
        rewatch()
        return {"ok": False, "error": f"files rewritten but projects.yaml reload failed: {exc}", **summary}
    rewatch()
    proj = projects.get(name)
    sync_stats: dict = {"upserted": 0, "deleted": 0}
    if proj is not None:
        sync_stats = sync_after_relocate(conn, proj, home=home)
    after = status_histogram(conn, name)
    after_n = sum(after.values())
    before = summary.get("before") or {}
    matched = before.get("count") == after_n and before.get("status") == after
    summary["after"] = {"count": after_n, "status": after}
    summary["sync"] = sync_stats
    summary["state_match"] = matched
    if not matched:
        summary["ok"] = False
        summary["error"] = "task count/status mismatch after relocate sync"
    return summary


def count_running(conn: sqlite3.Connection, project: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM tasks WHERE project = ? AND status = 'running'",
        (project,),
    ).fetchone()
    return int(row["n"]) if row is not None else 0


def validate_new_root(new_root: Path, queue_rel: str = "experiments/operator_queue") -> str | None:
    """Return an error message if ``new_root`` is not usable, else None."""
    if not new_root.exists():
        return f"new_root does not exist: {new_root}"
    if not new_root.is_dir():
        return f"new_root is not a directory: {new_root}"
    q = Path(queue_rel) if Path(queue_rel).is_absolute() else new_root / queue_rel
    if not q.is_dir():
        return f"queue dir missing at new_root: {q}"
    return None


def load_project_or_raise(home: Path, name: str) -> Project:
    projects = load_projects(home)
    if name not in projects:
        raise KeyError(f"project {name!r} not in projects.yaml")
    return projects[name]


def relocate_project_files(
    home: Path,
    conn: sqlite3.Connection,
    project: str,
    new_root: Path,
    *,
    queue_rel: str | None = None,
) -> dict:
    """Offline/core relocate: backup DB, rewrite root + yaml_source, return summary.

    Does not touch watches or run sync. Caller must refuse while running.
    """
    proj = load_project_or_raise(home, project)
    rel = queue_rel
    if rel is None:
        # Prefer the relative queue_dir from the old project when possible.
        try:
            rel = str(proj.queue_dir.relative_to(proj.root))
        except ValueError:
            rel = "experiments/operator_queue"
    err = validate_new_root(new_root, rel)
    if err:
        raise ValueError(err)
    before = status_histogram(conn, project)
    before_n = sum(before.values())
    bak = backup_queue_db(home)
    reg = registry_path(home)
    original_registry = reg.read_text(encoding="utf-8")
    # F-374: take the write lock and re-check under it - the tick could admit a task after the caller's check.
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    n_run = count_running(conn, project)
    if n_run:
        conn.rollback()
        raise ValueError(f"{n_run} task(s) running in {project}; stop them first")
    old_root = set_project_root(home, project, new_root)
    try:
        # F-373: no commit inside - a failed reload rolls the paths back together with projects.yaml.
        n_src = rewrite_yaml_source_prefix(conn, old_root, new_root, project=project, commit=False)
        after_projects = load_projects(home)
        new_proj = after_projects[project]
        conn.commit()
    except Exception:
        # F-316: not atomic before - projects.yaml pointed at the new folder while the DB still had old paths.
        conn.rollback()
        _atomic_write(reg, original_registry)
        raise
    from tqdaemon.messages import emit

    emit(
        home,
        "project.relocated",
        project,
        title=f"Project folder moved: {project}",
        summary=f"root: {old_root} -> {new_proj.root}",
        body="Paths inside your task YAMLs (command, args) and docs that name the old folder are yours to update.",
        dedupe_key=f"project.relocated:{old_root}:{new_proj.root}",
    )
    return {
        "ok": True,
        "project": project,
        "old_root": str(old_root),
        "new_root": str(new_proj.root),
        "queue_dir": str(new_proj.queue_dir),
        "backup": str(bak),
        "yaml_source_rewritten": n_src,
        "before": {"count": before_n, "status": before},
        "project_obj": new_proj,
    }
