"""Validate operator_queue YAML files for registered projects."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from tqdaemon.config import cfg_bool, db_path, load_projects
from tqdaemon.db import get_config, open_db, parse_task_yaml_many
from tqdaemon.project_rename import resolve_project_in_home
from tqdaemon.yaml_sync import iter_queue_files


def _get_historical_median_sec(conn, project: str, task_id: str) -> float | None:
    """W6.19: Return median wall-clock duration of completed runs for this task."""
    rows = conn.execute(
        "SELECT (julianday(finished_at) - julianday(started_at)) * 86400.0 AS dur "
        "FROM runs WHERE project = ? AND task_id = ? AND status = 'completed' "
        "AND finished_at IS NOT NULL AND started_at IS NOT NULL "
        "ORDER BY run_id DESC LIMIT 20",
        (project, task_id),
    ).fetchall()
    if not rows:
        return None
    durations = sorted(r["dur"] for r in rows if r["dur"] and r["dur"] > 0)
    if not durations:
        return None
    mid = len(durations) // 2
    if len(durations) % 2 == 0:
        return (durations[mid - 1] + durations[mid]) / 2.0
    return durations[mid]


def _project_for_path(yaml_path: Path, home: Path):
    """Resolve registered project owning yaml_path, or a synthetic Project."""
    from tqdaemon.config import Project

    projects = load_projects(home)
    for name, p in projects.items():
        try:
            yaml_path.relative_to(p.queue_dir)
            return name, p
        except ValueError:
            pass
    return "__unknown__", Project(
        name="__unknown__",
        root=yaml_path.parent.parent,
        queue_dir=yaml_path.parent,
    )


def _allow_remote_notify(home: Path):
    allow_remote = False
    conn = None
    db_file = db_path(home)
    if db_file.is_file():
        conn = open_db(db_file)
        try:
            allow_remote = cfg_bool(get_config(conn), "notify_allow_remote")
        except sqlite3.Error:
            pass
    return allow_remote, conn


def _cap_warnings(conn, project_name: str, task, yaml_path: Path, *, cap_warn_multiplier: float):
    warnings: list[dict[str, str]] = []
    if not (conn and task.wall_clock_cap_sec):
        return warnings
    try:
        median = _get_historical_median_sec(conn, project_name, task.task_id)
        if median and task.wall_clock_cap_sec > cap_warn_multiplier * median:
            warnings.append(
                {
                    "project": project_name,
                    "task_id": task.task_id,
                    "path": str(yaml_path),
                    "warning": (
                        f"wall_clock_cap_sec={task.wall_clock_cap_sec} is "
                        f"{task.wall_clock_cap_sec / median:.1f}× the historical median "
                        f"({median:.0f}s) — consider reducing"
                    ),
                }
            )
    except (sqlite3.Error, TypeError, ValueError):
        pass
    return warnings


def fix_file(yaml_path: Path, home: Path) -> dict[str, Any]:
    """Rewrite known legacy keys in one YAML. May drop comments (PyYAML dump)."""
    from tqdaemon.yaml_legacy import fix_legacy_yaml_file

    project_name, _project = _project_for_path(yaml_path, home)
    try:
        changes = fix_legacy_yaml_file(yaml_path, project_name=project_name)
        return {
            "project": project_name,
            "path": str(yaml_path),
            "changes": changes,
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001 - any fix error is reported per file
        return {
            "project": project_name,
            "path": str(yaml_path),
            "changes": [],
            "error": str(exc),
        }


def fix_home(home: Path) -> dict[str, Any]:
    """Rewrite legacy keys in all registered ``*.yaml`` queue files."""
    projects = load_projects(home)
    fixed: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for name, project in projects.items():
        if not project.queue_dir.is_dir():
            continue
        for yaml_path in iter_queue_files(project.queue_dir):
            try:
                from tqdaemon.yaml_legacy import fix_legacy_yaml_file

                changes = fix_legacy_yaml_file(yaml_path, project_name=name)
                if changes:
                    fixed.append(
                        {
                            "project": name,
                            "path": str(yaml_path),
                            "changes": changes,
                        }
                    )
            except Exception as exc:  # noqa: BLE001 - any fix error is reported per file
                errors.append(
                    {
                        "project": name,
                        "path": str(yaml_path),
                        "error": str(exc),
                    }
                )
    return {"fixed": fixed, "errors": errors, "files_rewritten": len(fixed)}


READ_THREADS = 8  # opening thousands of small files one by one was half of `tq validate` on a busy disk


def _read_all(paths: list[Path]) -> Iterator[tuple[Path, str | None]]:
    """(path, content) in order, read by a few threads; None when unreadable (the parser reports why)."""

    def read(path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    with ThreadPoolExecutor(READ_THREADS) as pool:
        yield from zip(paths, pool.map(read, paths), strict=True)


def _parse_collecting(
    yaml_path: Path, project: Any, allow_remote: bool, project_name: str, sink: list, text: str | None = None
) -> list:
    """Parse a task file; ``UserWarning``s the parser raises (ignored keys, absolute paths...) become report
    warnings instead of leaking to stderr as raw Python warnings in the middle of the report."""
    import warnings as _w

    with _w.catch_warnings(record=True) as caught:
        _w.simplefilter("always")
        tasks = parse_task_yaml_many(yaml_path, project, allow_remote_notify=allow_remote, text=text)
    for item in caught:
        if issubclass(item.category, UserWarning):
            sink.append({"project": project_name, "task_id": yaml_path.name, "warning": str(item.message)})
    return tasks


def validate_file(
    yaml_path: Path,
    home: Path,
    *,
    cap_warn_multiplier: float = 3.0,
    fix: bool = False,
) -> dict[str, Any]:
    """Validate a single YAML file. Ext.1: tq validate <path>."""
    fixed_info: list[dict[str, Any]] = []
    if fix:
        result = fix_file(yaml_path, home)
        if result.get("error"):
            return {
                "projects": 1,
                "ok": 0,
                "errors": [
                    {
                        "project": result["project"],
                        "path": result["path"],
                        "error": result["error"],
                    }
                ],
                "warnings": [],
                "fixed": [],
                "valid": False,
            }
        if result.get("changes"):
            fixed_info.append(result)

    project_name, project = _project_for_path(yaml_path, home)
    allow_remote, conn = _allow_remote_notify(home)

    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    ok_count = 0
    try:
        for task in _parse_collecting(yaml_path, project, allow_remote, project_name, warnings):
            ok_count += 1
            warnings.extend(
                _cap_warnings(
                    conn,
                    project_name,
                    task,
                    yaml_path,
                    cap_warn_multiplier=cap_warn_multiplier,
                )
            )
    except Exception as exc:  # noqa: BLE001 - any parse error is reported per file
        errors.append(
            {
                "project": project_name,
                "path": str(yaml_path),
                "error": str(exc),
            }
        )
    if conn:
        conn.close()
    return {
        "projects": 1,
        "ok": ok_count,
        "errors": errors,
        "warnings": warnings,
        "fixed": fixed_info,
        "valid": not errors,
    }


def deep_check(
    items: list[tuple[str, Path, Any]], conn: Any = None
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """``tq validate --deep``: can each enabled task actually run? Returns ``(errors, warnings)``.

    ``items`` are ``(project, yaml_path, QueueTask)``. Errors: command not found, dependency on a task that
    exists nowhere, resources above this host. Warnings: ``requires_paths`` missing (an earlier task may create them).
    """
    import os
    import shutil

    known: set[tuple[str, str]] = {(p, t.task_id) for p, _y, t in items}
    if conn is not None:
        try:
            known.update((r[0], r[1]) for r in conn.execute("SELECT project, task_id FROM tasks").fetchall())
        except sqlite3.Error:
            pass
    try:
        import psutil

        host_ram = psutil.virtual_memory().total / 2**30
    except Exception:  # noqa: BLE001 - psutil is optional; skip the RAM check without it
        host_ram = 0.0
    host_cpu = os.cpu_count() or 0
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def err(p: str, y: Path, what: str) -> None:
        errors.append({"project": p, "path": str(y), "error": what})

    for p, y, t in items:
        if not t.enabled:
            continue
        cmd = str(t.command)
        if not (Path(cmd).is_file() or shutil.which(cmd)):
            err(p, y, f"command not found: {cmd}")
        for rp in t.requires_paths:
            if not Path(rp).exists():
                warnings.append({"project": p, "task_id": t.task_id, "warning": f"requires_paths missing: {rp}"})
        for ref in (*t.depends_on, *t.depends_on_any):
            proj, sep, tid = str(ref).partition("/")
            key = (proj, tid) if sep else (p, str(ref))
            if key not in known:
                err(p, y, f"{t.task_id}: depends on unknown task {ref!r}")
        if host_ram and t.resources.ram_gib > host_ram:
            err(p, y, f"{t.task_id}: ram_gib {t.resources.ram_gib:g} exceeds host RAM {host_ram:.1f} GiB")
        if host_cpu and t.resources.cpu_cores > host_cpu:
            err(p, y, f"{t.task_id}: cpu_cores {t.resources.cpu_cores} exceeds host cores {host_cpu}")
    return errors, warnings


def validate_home(
    home: Path,
    *,
    cap_warn_multiplier: float = 3.0,
    fix: bool = False,
    deep: bool = False,
    project: str | None = None,
) -> dict[str, Any]:
    """Validate YAML files (all registered projects, or just ``project``). W6.19: warn when wall_clock_cap_sec > N× historical median."""
    fixed_info: list[dict[str, Any]] = []
    fix_errors: list[dict[str, str]] = []
    if fix:
        fr = fix_home(home)
        fixed_info = fr["fixed"]
        fix_errors = fr["errors"]

    projects = load_projects(home)
    if project is not None:
        project = resolve_project_in_home(home, project)  # an old name from `tq project rename` still works
        projects = {k: v for k, v in projects.items() if k == project}
    allow_remote, conn = _allow_remote_notify(home)
    errors: list[dict[str, str]] = list(fix_errors)
    warnings: list[dict[str, str]] = []
    ok_count = 0
    parsed: list[tuple[str, Path, Any]] = []
    for name, proj in projects.items():  # (`project` is the optional filter argument; do not shadow it)
        if not proj.queue_dir.is_dir():
            errors.append(
                {
                    "project": name,
                    "path": str(proj.queue_dir),
                    "error": "queue_dir missing",
                }
            )
            continue
        for yaml_path, text in _read_all(list(iter_queue_files(proj.queue_dir))):
            try:
                for task in _parse_collecting(yaml_path, proj, allow_remote, name, warnings, text):
                    ok_count += 1
                    parsed.append((name, yaml_path, task))
                    warnings.extend(
                        _cap_warnings(
                            conn,
                            name,
                            task,
                            yaml_path,
                            cap_warn_multiplier=cap_warn_multiplier,
                        )
                    )
            except Exception as exc:  # noqa: BLE001 - any parse error is reported per file
                errors.append(
                    {
                        "project": name,
                        "path": str(yaml_path),
                        "error": str(exc),
                    }
                )
    if deep:
        d_err, d_warn = deep_check(parsed, conn)
        errors.extend(d_err)
        warnings.extend(d_warn)
    if conn:
        conn.close()
    return {
        "projects": len(projects),
        "ok": ok_count,
        "errors": errors,
        "warnings": warnings,
        "fixed": fixed_info,
        "valid": not errors,
    }
