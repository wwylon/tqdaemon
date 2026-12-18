"""``tq run`` — one-off command as a queue YAML (no hand-written file)."""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

import yaml

from tqdaemon._cli_helpers import EXIT_UNREACHABLE, _daemon_running, offline_sqlite_write_blocked
from tqdaemon.waiting import print_wait_hint

RUN_USAGE = (
    "Usage: tq run [--project P] [--ram GiB] [--vram GiB] [--cpu N] [--follow] -- <command> [args...]\n"
    "  Writes an ad-hoc YAML into the project's queue dir via the daemon (same path as tq submit).\n"
    "  --project may be omitted when cwd is under a registered project root.\n"
    "  --follow prints the output until the task settles (exit 0 completed, 1 failed or stopped)."
)

WRAP_USAGE = (
    "Usage: tq wrap [--project P] [--ram GiB] [--gpu GiB|Ngb] [--vram GiB] [--cpu N] [--follow] -- <command> [args...]\n"
    "  Zero-config alias of `tq run` (infers project from cwd). `--gpu 4gb` means 4 GiB VRAM (`--vram`).\n"
    "  Same enqueue path as `tq run` / `tq submit`."
)


def _parse_gib(raw: str) -> float:
    """Parse ``4``, ``4g``, ``4gb``, ``4GiB`` into GiB float."""
    s = raw.strip().lower().replace(" ", "")
    for suf in ("gib", "gb", "gi", "g"):
        if s.endswith(suf):
            s = s[: -len(suf)]
            break
    return float(s)


def _pop_project(lst: list[str]) -> tuple[str | None, list[str]]:
    for i, a in enumerate(lst):
        if a == "--project" and i + 1 < len(lst):
            return lst[i + 1], lst[:i] + lst[i + 2 :]
        if a.startswith("--project="):
            return a.split("=", 1)[1], lst[:i] + lst[i + 1 :]
    return None, lst


def _pop_value(lst: list[str], flag: str) -> tuple[str | None, list[str]]:
    for i, a in enumerate(lst):
        if a == flag and i + 1 < len(lst):
            return lst[i + 1], lst[:i] + lst[i + 2 :]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1], lst[:i] + lst[i + 1 :]
    return None, lst


def _daemon_silent(home: Path) -> bool:
    if _daemon_running(home) is None:
        return False
    print("[ERROR] daemon is running but did not answer; refusing a direct SQLite write.", file=sys.stderr)
    return True


def project_from_cwd(home: Path, cwd: Path | None = None) -> str | None:
    """Longest registered project root that contains *cwd*, or None."""
    from tqdaemon.config import load_projects

    here = (cwd or Path.cwd()).resolve()
    best: tuple[int, str] | None = None
    for name, proj in load_projects(home).items():
        try:
            root = Path(proj.root).resolve()
        except OSError:
            continue
        try:
            here.relative_to(root)
        except ValueError:
            continue
        score = len(root.parts)
        if best is None or score > best[0]:
            best = (score, name)
    return best[1] if best else None


def _slug_cmd(argv: list[str]) -> str:
    base = Path(argv[0]).stem if argv else "cmd"
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", base).strip("-").lower() or "cmd"
    return slug[:40]


def build_run_yaml(
    argv: list[str],
    *,
    ram_gib: float | None = None,
    vram_gib: float | None = None,
    cpu_cores: float | None = None,
    task_id: str | None = None,
    via: str = "run",
) -> tuple[str, str]:
    """Return ``(task_id, yaml_text)`` for an ad-hoc one-shot task."""
    if not argv:
        raise ValueError("command required")
    tid = task_id or f"run-{_slug_cmd(argv)}-{time.strftime('%Y%m%d%H%M%S')}"
    resources: dict[str, float] = {}
    if cpu_cores is not None:
        resources["cpu_cores"] = float(cpu_cores)
    if ram_gib is not None:
        resources["ram_gib"] = float(ram_gib)
    if vram_gib is not None:
        resources["gpu_vram_gib"] = float(vram_gib)
    if not resources:
        resources = {"cpu_cores": 1, "ram_gib": 0.5}
    label = "tq wrap" if via == "wrap" else "tq run"
    doc: dict = {
        "task_id": tid,
        "description": f"{label}: {' '.join(argv)}"[:200],
        "command": argv[0],
        "args": list(argv[1:]),
        "enabled": True,
        "wall_clock_cap_sec": 86400,
        "priority": 50,
        "dispatch": "local",
        "resources": resources,
    }
    text = yaml.safe_dump(doc, default_flow_style=False, sort_keys=False)
    return tid, text


def _queued(home: Path, project: str, ids: list[str], *, follow: bool) -> int:
    for task_id in ids:
        print(f"Queued: {project}/{task_id}", flush=True)
    if follow:
        from tqdaemon._cli_task import follow_log

        return follow_log(home, f"{project}/{ids[0]}")
    print_wait_hint([f"{project}/{t}" for t in ids], project=project)
    return 0


def cmd_run(home: Path, rest: list[str], *, wrap: bool = False) -> int:
    usage = WRAP_USAGE if wrap else RUN_USAGE
    if not rest or rest[0] in ("-h", "--help"):
        print(usage)
        return 0 if rest and rest[0] in ("-h", "--help") else 1

    split = rest.index("--") if "--" in rest else len(rest)  # a command's own --follow stays with it
    follow = "--follow" in rest[:split]
    if follow:
        i = rest.index("--follow")
        rest = rest[:i] + rest[i + 1 :]
    project, rest = _pop_project(rest)
    ram_s, rest = _pop_value(rest, "--ram")
    vram_s, rest = _pop_value(rest, "--vram")
    gpu_s, rest = _pop_value(rest, "--gpu")
    cpu_s, rest = _pop_value(rest, "--cpu")

    if "--" in rest:
        i = rest.index("--")
        if rest[:i]:
            print(f"Error: unexpected arguments before --: {' '.join(rest[:i])}\n{usage}", file=sys.stderr)
            return 2
        argv = rest[i + 1 :]
    else:
        argv = rest

    if not argv:
        print(usage, file=sys.stderr)
        return 1

    if vram_s is not None and gpu_s is not None:
        print(f"Error: pass only one of --vram / --gpu\n{usage}", file=sys.stderr)
        return 2
    try:
        ram = float(ram_s) if ram_s is not None else None
        if gpu_s is not None:
            vram = _parse_gib(gpu_s)
        else:
            vram = float(vram_s) if vram_s is not None else None
        cpu = float(cpu_s) if cpu_s is not None else None
        if ram is not None and ram <= 0:
            raise ValueError("ram")
        if vram is not None and vram <= 0:
            raise ValueError("vram")
        if cpu is not None and cpu <= 0:
            raise ValueError("cpu")
    except ValueError:
        print(f"Error: --ram / --vram / --gpu / --cpu must be positive numbers\n{usage}", file=sys.stderr)
        return 2

    if not project:
        project = project_from_cwd(home)
    if not project:
        print(
            "Error: no --project and cwd is not under a registered project root.\n"
            "  Register one in ~/.tqdaemon/projects.yaml (or: tq projects), then retry.",
            file=sys.stderr,
        )
        return 1

    tid, yaml_text = build_run_yaml(argv, ram_gib=ram, vram_gib=vram, cpu_cores=cpu, via="wrap" if wrap else "run")
    filename = f"{tid}.yaml"

    from tqdaemon.config import db_path, load_projects
    from tqdaemon.db import open_db
    from tqdaemon.master_client import via_master
    from tqdaemon.submit import SubmitError, submit_yaml_to_queue
    from tqdaemon.submit_keys import body_hash

    bucket = int(time.time() // 600)
    client_key = f"cli-run-{body_hash(yaml_text, filename)[:32]}-{bucket}"
    body = {"project": project, "yaml_text": yaml_text, "filename": filename, "client_key": client_key}
    resp = via_master(home, "POST", "/api/cli/add", body=body)
    if resp is not None and resp.get("unreachable") and "did not answer" in str(resp.get("error", "")):
        time.sleep(2.0)
        resp = via_master(home, "POST", "/api/cli/add", body=body, timeout=30.0)
    if resp is not None:
        if not resp.get("ok"):
            print(f"run failed: {resp.get('error', resp)}", file=sys.stderr)
            return 1
        return _queued(home, project, resp.get("task_ids") or [tid], follow=follow)

    if _daemon_silent(home):
        print("daemon unreachable", file=sys.stderr)
        return EXIT_UNREACHABLE
    blocked = offline_sqlite_write_blocked(home)
    if blocked:
        print(f"run failed: {blocked}", file=sys.stderr)
        return 1
    proj = load_projects(home).get(project)
    if proj is None:
        print(f"Unknown project '{project}'. Add it to ~/.tqdaemon/projects.yaml", file=sys.stderr)
        return 1
    print("[tq] daemon unreachable; writing SQLite directly (offline repair)", file=sys.stderr)
    db = open_db(db_path(home))
    try:
        result = submit_yaml_to_queue(
            db,
            proj,
            yaml_text,
            filename=filename,
            client_key=client_key,
            via="cli",
            operator=(os.environ.get("TQ_OPERATOR") or None),
            client="tq-cli",
        )
    except SubmitError as exc:
        print(f"run failed: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()
    return _queued(home, project, result.get("task_ids") or [tid], follow=follow)


def cmd_wrap(home: Path, rest: list[str]) -> int:
    """C-030: zero-config alias of ``tq run`` with ``--gpu Ng`` VRAM shorthand."""
    return cmd_run(home, rest, wrap=True)
