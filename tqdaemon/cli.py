"""tq — shared task queue CLI.

Daemon
  tq start                          Start the daemon (background, detached)
  tq stop-daemon [--force] [--keep-runs | --stop-tasks]  Shut daemon down (--keep-runs: runs survive; --stop-tasks: stop them first)
  tq drain [on | off | status]      Stop starting new tasks (running ones finish); for a slow restart
  tq messages list|check|test|ack|subscribe|broadcast   Project messages: what tqdaemon tells projects, and where (docs/messaging.md)
  tq messages list [--project P] [--channel C] [--all] [--limit N]   Recent messages (--all includes acknowledged)
  tq messages test <project> [--channel C]   Send a test message and show the delivery results
  tq messages ack <id> | --all [--project P]   Acknowledge one message, or every open one (of a project)
  tq messages subscribe <project> <channel> [mask ...] [--min-severity S]   Set a subscription (no mask = unsubscribe)
  tq messages broadcast <kind> --title T [--summary S] [--body B] [--severity S] [--project P ...]   News to projects
  tq restart [--force]              Stop (wait for exit) then start; refuses while tasks run (adoptable runs survive)
  tq doctor [--json] [--torch] [--fix|--dry-run]     Health; --fix/--dry-run list remediations (no writes)
  tq port [--free]                  Print the daemon's web_port; --free: a TCP port nothing listens on (for ad-hoc servers)
  tq log [--bytes N] [--grep PAT]   Tail daemon.log (scheduler stdout; not task logs)
  tq detect                         Detect host hardware
  tq master-status                  Who holds master_lease
  tq master-migrate <url>           Live migrate to a standby master

Inspect queue
  tq status [--project P] [--json]  Running + recent runs
  tq list [--project P] [-v] [--tag T] [--suite S]  Full queue table
  tq describe <project/task_id>     Full details for one task
  tq top [--once] [--json]         Live running-task view pushed by the daemon (SSE); --json = NDJSON
  tq watch [--interval SEC]         Live refresh of status
  tq wait <project/task_id ...|--suite S|--group G|--tag T|--mine> [--any] [--timeout SEC] [--json]
                                   Block until tasks settle (exit 0 ok, 1 failed, 2 timeout, 3 not found)
  tq my-tasks [--operator NAME]     Tasks for TQ_OPERATOR / --operator
  tq agents [--days N] [--by dims] [--task-by dims] [--json]
  tq health [--line] [--plain] [--json] [--ack]   Red/amber/green queue health (status lines, alerts)
                                   Usage analytics: who calls what, task provenance and outcomes
  tq capacity                       Cluster free/total CPU RAM GPU
  tq plan [N] [--json]              Dry-run: which queued tasks would start next (approximate)
  tq fair-share                     Decayed GPU fair-share debt
  tq report [--project P] [--days N] Aggregate runs / error codes
  tq report host [--days N] [--json] When the computer is full, slowed down or unused; cost of more tasks at once
  tq report usage [--days N | --from D --to D] [--next 24h] [--accuracy]  CPU, GPU and time per project
  tq report --hygiene [--days N] [--older-than 30d] [--project P] [--json]
  tq hygiene …                     Alias for report --hygiene (churn, multi-use, archive proposals)

Tasks
  tq sync [PROJECT ...] [--force] [--require-daemon]  Re-sync registered project YAML dirs (exit 3 offline)
  tq archive [PROJECT ...] [--older-than 30d] [--status completed,failed] [--max-completed-runs N] [--task-glob PATTERN] [--dry-run]
                                    Export old finished tasks to <home>/archive/*.jsonl and drop them from the queue
  tq add <yaml> --project P         Enqueue from a YAML file (via master HTTP)
  tq submit <yaml> --project P      Alias for add
  tq run [--project P] [--ram GiB] [--vram GiB] [--cpu N] [--follow] -- <cmd…>
                                    One-off: write ad-hoc YAML + enqueue (cwd project if --project omitted)
  tq wrap [--project P] [--ram GiB] [--gpu Ng|Ngb] [--vram GiB] [--cpu N] [--follow] -- <cmd…>
                                    Alias of run; `--gpu 4gb` sets VRAM (C-030)
  tq validate [--fix] [--deep] [--json] [--project P] [path.yaml]  Lint YAMLs; --fix rewrites legacy keys; --deep also checks command, deps, host fit
  tq stop <project/task_id> [--force]  Graceful stop (checkpoints first)
  tq stop <project/task_id> --now   Hard stop: kill the process tree immediately (also --project P --now)
  tq stop --project P               Stop all running tasks in project P
  tq suspend <project/task_id>      Cooperative suspend (exit 75)
  tq hold <project/task_id> [--for SEC] [--reason TEXT]
  tq approve <project/task_id>     Grant one start to a requires_approval task
                                    Cooperative in-process idle (keeps RAM/GPU; not project freeze)
  tq unhold <project/task_id>       Clear a cooperative hold
  tq retry <project/task_id> [--downstream] [--enable-downstream]
                                    Re-queue (+ dependents; optional enable-then-retry)
  tq retry <project/task_id> --fresh  Start over: use args, not resume_args
  tq retry --project P              Retry all terminal-retryable in P
  tq reverify <project/root> --up-to <task_id>
                                    Enable root→target, disable other downstream, retry
  tq locks [--json]                 Active resource locks, holders, waiters
  tq force <project/task_id>        Bypass resource gates once
  tq start-now <project/task_id>    Start first in line, ignoring RAM/VRAM held for other tasks
  tq limits [NODE [field=val …]]    Limits tree all > sets > projects (NODE: all | set path | project)
  tq remove <project/task_id> [--force]  Unregister from DB
  tq remove --project P [--force]        Purge all tasks+runs for project P from DB
  tq patch <project/task_id> k=v… [--force]  Patch priority|enabled|wall_clock_cap_sec|max_attempts
  tq claim <project/task_id>        Take ownership (sets started_by from TQ_OPERATOR)
  tq version | tq --version         Print package version
  tq clone <project/task_id> <new_id> [--set k=v]  New task YAML copied from an existing task
  tq diff <run_a> <run_b> | <P/T> [--json]  Compare two runs (result, peaks, command, git state, metrics)
  tq why <project/task_id> [--json] Why a task is (not) running: block reason, deps, pause, dry-run verdict
  tq priority <project/task_id> <N> [--force]  Live priority (higher = sooner)
  tq logs <project/task_id> [--bytes N] [--grep PAT] [--jsonl] [-f]  Tail task log (-f follows until it settles; exit codes as `tq wait`)
  tq result <project/task_id>       Last non-empty log line (exit 0 iff completed)
  tq tail <project/task_id> [--last N]  Follow log, or dump last N lines and exit
  tq diagnose <project/task_id>     Task + runs + log tail + worker bundle
  tq lease acquire --vram GiB [--ttl SEC] | release <id> | list   Ad-hoc GPU leases admitted by the scheduler
  tq gpu run --vram GiB [--ttl SEC] -- <cmd>  Run a command under a GPU lease (waits, runs, releases)
  tq hint show <project/task_id>    Explain where a task's RAM hint comes from
  tq hint reset <project/task_id> [--run N]  Clear bad peak RAM/VRAM samples feeding admission hints
  tq explain <error_code|project/task>  Describe a tq.* code, or RCA for a task (why + diagnose summary)
  tq deps <project/task_id> [--mermaid]  Dependency tree
  tq deps [project] --dead [--drop]  Tasks waiting for a disabled/missing dependency; --drop removes it from the YAML
  tq tag add|rm <project/task_id> <tags…>
  tq group list|stop|retry <project> <group>
  tq metrics <project/task_id> [--json] [--samples N]  UI/MCP progress payload

Projects
  tq init [NAME] [--root DIR] [--template NAME]  Register DIR as a project; optional recipe YAML (see --list-templates)
  tq projects [--validate]          List registered projects
  tq set tree|show|assign|clear|rename|freeze|…  Project-set tree (not task group:)
  tq resync <project> [--worker ID] Force allowlisted file re-sync to workers
  tq pause|resume <project>         Pause / resume scheduling
  tq freeze|unfreeze <project>      Freeze / unfreeze project
  tq steer [<project> first|boost|normal|throttle|idle|hold] [--tasks N] [--for 2h | --until-empty] [--clear]
                                    Which project gets free slots first; running tasks are never stopped
  tq release <project>              Drop queue-dir watch (Windows folder move)
  tq project rename <old> <new> [--dry-run] [--no-alias]  Rename a project id with its history (alias keeps the old name working)
  tq project alias [list | rm <old>]  Old project names that still resolve
  tq relocate <project> <new_root>  Rewrite root + yaml_source after a move
  tq suite list|…                   Named suites
  tq bundle <project>               Create a project bundle

Workers / power
  tq worker list                    Registered workers
  tq worker why <worker_id> <project/task_id>  Why this worker can/cannot accept that task
  tq worker remove <worker_id>      Deregister a worker
  tq worker build-wheel             Wheel for worker auto-upgrade
  tq worker config-master --host H  Emit join YAML for a worker (secret)
  tq worker setup --from <join.yaml>  Bootstrap worker from join file
  tq worker setup --master <url>    Clone projects + venvs on a worker
  tq worker --master <url> --worker-id <id>  Start worker agent
  tq worker sync <worker_id>        Queue git pull + uv sync on worker
  tq worker outbox [--clear-quarantine]  Pending/quarantined finalize files
  tq worker doctor [--master URL]   Local worker diagnostics (I5)
  tq sleep|wake <key> [--project P] Host sleep / wake helpers

Config / maintenance
  tq config get|set k=v…            Resource limits and knobs
  tq migrate priority-invert [--dry-run]  Remap priorities 100-N (once per home)
  tq completion bash|zsh|pwsh       Print a shell completion script (e.g. tq completion bash >> ~/.bashrc)
  tq prune [--apply] [--verbose]    Delete old logs/runs (dry-run default)
  tq export [path.tar.gz] [--with-logs] [--with-token]
  tq import <path.tar.gz> [--force]
  tq token generate                 Create and store auth_token
  tq usage                          CLI command usage counts
  tq mcp                            Stdio MCP server

Notes
  --force on stop/remove/priority/retry/patch/hold/unhold overrides started_by vs TQ_OPERATOR
  ownership (and claims or clears started_by). tq claim is the explicit handover.
  Daemon stdout is {TQDAEMON_HOME}/daemon.log — use `tq log`, not `tq logs`.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path

from tqdaemon._cli_admin import *
from tqdaemon._cli_helpers import (
    _daemon_running,
    _db,
    _ensure_python,
    _home,
    _pid_path,
    _split_key,
    _ui_url,
    _web_port,
    emit_json,
)
from tqdaemon._cli_project import *
from tqdaemon._cli_task import *
from tqdaemon._cli_worker import *
from tqdaemon.flagparse import FlagError, parse_flags
from tqdaemon.init_templates import TEMPLATES, apply_template, list_templates
from tqdaemon.mutations import approve_op
from tqdaemon.outage import warn_if_down
from tqdaemon.project_init import InitError, register
from tqdaemon.worker_accept import diagnose_worker_accept

# ── arg helpers (shared by command wrappers) ─────────────────────────────────


_log = logging.getLogger(__name__)


def _pop_project(lst: list[str]) -> tuple[str | None, list[str]]:
    for i, a in enumerate(lst):
        if a == "--project" and i + 1 < len(lst):
            return lst[i + 1], lst[:i] + lst[i + 2 :]
        if a.startswith("--project="):
            return a.split("=", 1)[1], lst[:i] + lst[i + 1 :]
    return None, lst


def _pop_flag(lst: list[str], flag: str) -> tuple[bool, list[str]]:
    if flag in lst:
        i = lst.index(flag)
        return True, lst[:i] + lst[i + 1 :]
    return False, lst


def _pop_value(lst: list[str], flag: str) -> tuple[str | None, list[str]]:
    for i, a in enumerate(lst):
        if a == flag and i + 1 < len(lst):
            return lst[i + 1], lst[:i] + lst[i + 2 :]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1], lst[:i] + lst[i + 1 :]
    return None, lst


def _parse_kv_flags(rest: list[str], spec: dict) -> tuple[dict, list[str]]:
    """Parse multiple --flag / --flag=VAL arguments in one pass.

    spec: {flag_name: converter_or_None}  (None keeps the raw string)
    Returns (values, remaining_args).  Flags absent from rest are not in the dict.
    """
    vals: dict = {}
    remaining = list(rest)
    for flag, conv in spec.items():
        raw, remaining = _pop_value(remaining, flag)
        if raw is not None:
            vals[flag] = conv(raw) if conv is not None else raw
    return vals, remaining


# ── thin command wrappers: (home, rest) -> int ───────────────────────────────


def _reject_args(name: str, rest: list[str]) -> int | None:
    """Usage error (exit 2) for a command that takes no arguments, so `tq start --help` cannot act."""
    if rest:
        print(f"Usage: tq {name}   (takes no arguments; got: {' '.join(rest)})")
        return 2
    return None


def _reject_leftover(cmd: str, rest: list[str], *, usage: str, exit_code: int = 2) -> int | None:
    """F-213: after flags/positional are consumed, refuse unexpected trailing argv."""
    if not rest:
        return None
    print(f"Unexpected argument(s) for tq {cmd}: {' '.join(rest)}")
    print(f"Usage: {usage}")
    return exit_code


def _cmd_start(home: Path, rest: list[str]) -> int:
    bad = _reject_args("start", rest)
    if bad is not None:
        return bad
    return cmd_start(home) or 0


def _cmd_stop_daemon(home: Path, rest: list[str]) -> int:
    force = "--force" in rest
    keep_runs = "--keep-runs" in rest
    stop_tasks = "--stop-tasks" in rest
    usage = "stop-daemon [--force] [--keep-runs | --stop-tasks]"
    bad = _reject_args(usage, [a for a in rest if a not in ("--force", "--keep-runs", "--stop-tasks")])
    if bad is not None:
        return bad
    if keep_runs and stop_tasks:
        print(f"--keep-runs and --stop-tasks exclude each other. Usage: tq {usage}")
        return 2
    return cmd_stop_daemon(home, force=force, keep_runs=keep_runs, stop_tasks=stop_tasks) or 0


def _cmd_drain(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_admin import cmd_drain

    if len(rest) > 1 or (rest and rest[0] not in ("on", "off", "status")):
        print("Usage: tq drain [on | off | status]")
        return 1
    return cmd_drain(home, rest[0] if rest else "status")


def _cmd_messages(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_messages import cmd_messages

    return cmd_messages(home, rest)


def _cmd_restart(home: Path, rest: list[str]) -> int:
    timeout = 180.0
    force = "--force" in rest
    rest2 = [a for a in rest if a != "--force"]
    if rest2 and rest2[0].startswith("--timeout="):
        try:
            timeout = float(rest2[0].split("=", 1)[1])
        except ValueError:
            print("Usage: tq restart [--timeout=SEC] [--force]")
            return 1
        rest2 = rest2[1:]
    elif rest2 and rest2[0] == "--timeout" and len(rest2) > 1:
        try:
            timeout = float(rest2[1])
        except ValueError:
            print("Usage: tq restart [--timeout=SEC] [--force]")
            return 1
        rest2 = rest2[2:]
    if rest2:
        print("Usage: tq restart [--timeout=SEC] [--force]")
        return 1
    return cmd_restart(home, timeout_sec=timeout, force=force) or 0


def _cmd_status(home: Path, rest: list[str]) -> int:
    project, rest = _pop_project(rest)
    as_json, rest = _pop_flag(rest, "--json")
    bad = _reject_leftover("status", rest, usage="tq status [--project P] [--json]")
    if bad is not None:
        return bad
    return cmd_status(home, project, as_json=as_json)


def _cmd_list(home: Path, rest: list[str]) -> int:
    # F-278: flagparse (was hand-rolled _pop_flag / _parse_kv_flags).
    from tqdaemon.flagparse import FlagError, parse_flags

    project, rest = _pop_project(rest)
    try:
        opts, leftover = parse_flags(
            rest,
            bools=("verbose", "json", "artifacts"),
            values=("suite", "status", "worker", "limit", "offset"),
            repeat=("tag",),
            aliases={"-v": "verbose"},
        )
    except FlagError as exc:
        print(f"Usage: tq list [--project P] … ({exc})")
        return 1
    if leftover:
        print(f"Unknown argument: {leftover[0]}")
        return 1

    limit: int | None = None
    if opts.get("limit") is not None:
        try:
            limit = int(str(opts["limit"]))
        except ValueError:
            print("Usage: tq list --limit N (N must be an integer)")
            return 1
    offset = 0
    if opts.get("offset") is not None:
        try:
            offset = int(str(opts["offset"]))
        except ValueError:
            print("Usage: tq list --offset N (N must be an integer)")
            return 1
    tags_filter = list(opts.get("tag") or [])  # type: ignore[arg-type]

    return cmd_list(
        home,
        project,
        tags=tags_filter or None,
        suite=opts.get("suite"),  # type: ignore[arg-type]
        status_filter=opts.get("status"),  # type: ignore[arg-type]
        worker_filter=opts.get("worker"),  # type: ignore[arg-type]
        verbose=bool(opts.get("verbose")),
        as_json=bool(opts.get("json")),
        limit=limit,
        offset=offset,
        artifacts=bool(opts.get("artifacts")),
    )


def _cmd_describe(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq describe <project/task_id>")
        return 1
    key, *extra = rest
    bad = _reject_leftover("describe", extra, usage="tq describe <project/task_id>")
    if bad is not None:
        return bad
    return cmd_describe(home, key)


def _cmd_sync(home: Path, rest: list[str]) -> int:
    require_daemon, rest = _pop_flag(rest, "--require-daemon")
    force, rest = _pop_flag(rest, "--force")
    # README spelling: ``tq sync --project NAME`` is the same as ``tq sync NAME``.
    from tqdaemon.flagparse import FlagError, parse_flags

    try:
        opts, pos = parse_flags(rest, repeat=["project"])
    except FlagError:  # a trailing "--project" without a value stays an (unknown) option, as before
        opts, pos = {"project": []}, rest
    rest = [*opts["project"], *pos]  # type: ignore[misc]
    bad = [a for a in rest if a.startswith("-")]
    if bad:
        print(f"Unknown option(s): {' '.join(bad)}")
        print("Usage: tq sync [PROJECT ...] [--force] [--require-daemon]")
        return 1
    return cmd_sync(home, require_daemon=require_daemon, projects=rest or None, force=force)


def _cmd_archive(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_project import cmd_archive
    from tqdaemon.flagparse import FlagError, parse_flags

    usage = (
        "Usage: tq archive [PROJECT ...] [--older-than 30d] [--status completed,failed] "
        "[--max-completed-runs N] [--task-glob PATTERN] [--dry-run]"
    )
    try:
        opts, pos = parse_flags(
            rest,
            bools=["dry-run"],
            values=["older-than", "status", "max-completed-runs", "task-glob"],
            repeat=["project"],
        )
    except FlagError:
        print(usage)
        return 1
    if any(a.startswith("-") for a in pos):
        print(usage)
        return 1
    days = 30.0
    older = opts["older-than"]
    if older is not None:
        v = str(older)
        try:
            days = float(v[:-1]) if v.endswith("d") else float(v)
        except ValueError:
            print(usage)
            return 1
    statuses: list[str] | None = None
    if opts["status"] is not None:
        statuses = [x for x in str(opts["status"]).split(",") if x]
    max_completed_runs: int | None = None
    if opts["max-completed-runs"] is not None:
        try:
            max_completed_runs = int(str(opts["max-completed-runs"]))
        except ValueError:
            print(usage)
            return 1
    projects = [*opts["project"], *pos]  # type: ignore[misc]
    return cmd_archive(
        home,
        projects=projects or None,
        older_than_days=days,
        statuses=statuses,
        dry_run=bool(opts["dry-run"]),
        max_completed_runs=max_completed_runs,
        task_glob=str(opts["task-glob"]) if opts["task-glob"] is not None else None,
    )


def _cmd_retry(home: Path, rest: list[str]) -> int:
    # R2: collect --set flags before project-popping
    from tqdaemon.flagparse import FlagError, parse_flags

    try:
        opts, rest = parse_flags(
            rest,
            bools=["downstream", "enable-downstream", "force", "fresh"],
            values=["status"],
            repeat=["set"],
            aliases={"-d": "--downstream"},
        )
    except FlagError as exc:
        print(f"Error: {exc} (--flag or --flag=value)" if "--set" in str(exc) else f"Error: {exc}")
        return 1
    set_args: list[str] = list(opts["set"])  # type: ignore[arg-type]
    downstream = bool(opts["downstream"])
    enable_downstream = bool(opts["enable-downstream"])
    force = bool(opts["force"])
    fresh = bool(opts["fresh"])
    status_filter: str | None = opts.get("status") or None  # type: ignore[assignment]
    project, rest2 = _pop_project(rest)
    if fresh and (project or len(rest2) != 1 or downstream or enable_downstream or set_args):
        print("Usage: tq retry <project/task_id> --fresh (one task, without --downstream / --set)")
        return 1
    if project and rest2:
        print("Error: --project and explicit task ID are mutually exclusive")
        return 1
    if project and not rest2:
        if downstream or enable_downstream:
            print("Usage: tq retry <project/task_id> --downstream [--enable-downstream]")
            return 1
        if set_args:
            print("Usage: tq retry <project/task_id> --set … (not with --project alone)")
            return 1
        return cmd_retry_project(home, project, status_filter=status_filter) or 0
    if rest2:
        if status_filter:
            print("Usage: --status is only valid with tq retry --project P")
            return 1
        if len(rest2) > 1:
            if downstream or enable_downstream or set_args:
                print("Usage: multi-ID retry cannot combine with --downstream / --set")
                return 1
            from tqdaemon._cli_project import cmd_retry_keys

            return cmd_retry_keys(home, rest2)
        return cmd_retry(
            home,
            rest2[0],
            set_args=set_args or None,
            fresh=fresh,
            downstream=downstream,
            enable_downstream=enable_downstream,
            force=force,
        )
    print(
        "Usage: tq retry <project/task_id>… [--downstream] [--enable-downstream] [--force] [--fresh] "
        "[--set --flag=val ...] | tq retry --project P [--status STATUS]"
    )
    return 1


def _cmd_add(home: Path, rest: list[str]) -> int:
    project, rest2 = _pop_project(rest)
    if not rest2 or not project:
        print("Usage: tq add <yaml> --project PROJECT")
        print("       tq submit <yaml> --project PROJECT   (alias; goes through master HTTP)")
        return 1
    cmd_add(home, rest2[0], project)
    return 0


def _cmd_wrap(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_run import cmd_wrap

    return cmd_wrap(home, rest)


def _cmd_run(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_run import cmd_run

    return cmd_run(home, rest)


def _cmd_stop(home: Path, rest: list[str]) -> int:
    project, rest2 = _pop_project(rest)
    force, rest2 = _pop_flag(rest2, "--force")
    hard, rest2 = _pop_flag(rest2, "--now")
    stop_reason, rest2 = _pop_value(rest2, "--reason")
    usage = "tq stop <project/task_id> [--now] [--force] [--reason TEXT] | tq stop --project P [--now]"
    if project and rest2:
        print("Error: --project and explicit task ID are mutually exclusive")
        return 1
    if project and not rest2:
        return cmd_stop_project(home, project, hard=hard)
    if rest2:
        key, *extra = rest2
        bad = _reject_leftover("stop", extra, usage=usage)
        if bad is not None:
            return bad
        return cmd_stop(home, key, force=force, reason=stop_reason, hard=hard)
    print(f"Usage: {usage}")
    return 1


def _cmd_suspend(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq suspend <project/task_id>")
        return 1
    key, *extra = rest
    bad = _reject_leftover("suspend", extra, usage="tq suspend <project/task_id>")
    if bad is not None:
        return bad
    return cmd_suspend(home, key)


def _cmd_approve(home: Path, rest: list[str]) -> int:
    if len(rest) != 1 or "/" not in rest[0]:
        print("Usage: tq approve <project/task_id>", file=sys.stderr)
        return 2
    result = approve_op(home, *rest[0].split("/", 1))
    print(result.get("message") or f"Error: {result.get('error', result)}")
    return 0 if result.get("ok") else 1


def _cmd_hold(home: Path, rest: list[str]) -> int:
    dur_s, rest2 = _pop_value(rest, "--for")
    reason, rest2 = _pop_value(rest2, "--reason")
    usage = "tq hold <project/task_id> [--for SEC] [--reason TEXT]"
    if not rest2:
        print(f"Usage: {usage}")
        return 1
    from tqdaemon.mutations import parse_hold_seconds

    duration_sec, dur_err = parse_hold_seconds(dur_s)
    if dur_err:
        print(f"Error: --for: {dur_err}")
        return 1
    key, *extra = rest2
    bad = _reject_leftover("hold", extra, usage=usage)
    if bad is not None:
        return bad
    return cmd_hold(home, key, duration_sec=duration_sec, reason=reason)


def _cmd_unhold(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq unhold <project/task_id>")
        return 1
    key, *extra = rest
    bad = _reject_leftover("unhold", extra, usage="tq unhold <project/task_id>")
    if bad is not None:
        return bad
    return cmd_unhold(home, key)


def _cmd_pause(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq pause <project>")
        return 1
    if len(rest) > 1 or rest[0].startswith("-"):
        print("Usage: tq pause <project>")
        return 2
    return cmd_pause(home, rest[0]) or 0


def _cmd_resume(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq resume <project>")
        return 1
    if len(rest) > 1 or rest[0].startswith("-"):
        print("Usage: tq resume <project>")
        return 2
    return cmd_resume_project(home, rest[0]) or 0


def _cmd_freeze(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq freeze <project>")
        return 1
    if len(rest) > 1 or rest[0].startswith("-"):
        print("Usage: tq freeze <project>")
        return 2
    return cmd_freeze(home, rest[0]) or 0


def _cmd_steer(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_steer import cmd_steer

    return cmd_steer(home, rest)


def _cmd_unfreeze(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq unfreeze <project>")
        return 1
    if len(rest) > 1 or rest[0].startswith("-"):
        print("Usage: tq unfreeze <project>")
        return 2
    return cmd_unfreeze(home, rest[0]) or 0


def _cmd_release(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq release <project>")
        return 1
    if len(rest) > 1 or rest[0].startswith("-"):
        print("Usage: tq release <project>")
        return 2
    from tqdaemon._cli_project import cmd_release

    return cmd_release(home, rest[0]) or 0


def _cmd_relocate(home: Path, rest: list[str]) -> int:
    if len(rest) != 2 or rest[0].startswith("-") or rest[1].startswith("-"):
        print("Usage: tq relocate <project> <new_root>")
        return 1 if not rest else 2
    from tqdaemon._cli_project import cmd_relocate

    return cmd_relocate(home, rest[0], rest[1]) or 0


def _cmd_patch(home: Path, rest: list[str]) -> int:
    force, rest = _pop_flag(rest, "--force")
    if len(rest) < 2:
        print("Usage: tq patch <project/task_id> k=v [k=v ...] [--force]")
        return 1
    return cmd_patch(home, rest[0], rest[1:], force=force)


def _cmd_claim(home: Path, rest: list[str]) -> int:
    if len(rest) != 1 or rest[0].startswith("-"):
        print("Usage: tq claim <project/task_id>   (requires TQ_OPERATOR)")
        return 1
    from tqdaemon._cli_task import cmd_claim

    return cmd_claim(home, rest[0])


def _cmd_version(_home: Path, _rest: list[str]) -> int:
    from tqdaemon import __version__

    print(__version__)
    return 0


def _cmd_force(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq force <project/task_id>")
        return 1
    return cmd_force(home, rest[0])


def _cmd_start_now(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq start-now <project/task_id>")
        return 1
    return cmd_force(home, rest[0], start_now=True)


def _cmd_reverify(home: Path, rest: list[str]) -> int:
    from tqdaemon.flagparse import FlagError, parse_flags

    try:
        opts, pos = parse_flags(rest, values=["up-to"])
    except FlagError:
        opts, pos = {"up-to": None}, []
    up_to = opts["up-to"]
    key = next((a for a in pos if not a.startswith("-")), None)
    if not key or not up_to:
        print("Usage: tq reverify <project/root_task_id> --up-to <task_id>")
        return 1
    return cmd_reverify(home, key, up_to)


def _cmd_locks(home: Path, rest: list[str]) -> int:
    as_json, rest = _pop_flag(rest, "--json")
    return cmd_locks(home, as_json=as_json)


def _cmd_remove(home: Path, rest: list[str]) -> int:
    force, rest = _pop_flag(rest, "--force")
    project_flag, rest = _pop_value(rest, "--project")
    usage = "tq remove <project/task_id> [--force] | tq remove --project P [--force]"
    if project_flag and rest:
        print("Error: --project and explicit task ID are mutually exclusive")
        return 1
    if project_flag:
        bad = _reject_leftover("remove", rest, usage=usage)
        if bad is not None:
            return bad
        return cmd_remove_project(home, project_flag, force=force)
    if not rest:
        print("Usage: tq remove <project/task_id> [--force]")
        print("       tq remove --project P [--force]   (purge all tasks+runs for project P from DB)")
        return 1
    key, *extra = rest
    bad = _reject_leftover("remove", extra, usage=usage)
    if bad is not None:
        return bad
    return cmd_remove(home, key, force=force)


def _cmd_priority(home: Path, rest: list[str]) -> int:
    force, rest = _pop_flag(rest, "--force")
    if len(rest) != 2:
        print("Usage: tq priority <project/task_id> <N> [--force]", file=sys.stderr)
        return 2
    try:
        n = int(rest[1])
    except ValueError:
        n = -1
    if not 0 <= n <= 100:
        print("Usage: tq priority <project/task_id> <N> [--force]  (N must be an integer 0-100)", file=sys.stderr)
        return 2
    return cmd_priority(home, rest[0], n, force=force)


def _cmd_migrate(home: Path, rest: list[str]) -> int:
    return cmd_migrate(home, rest)


def _cmd_config(home: Path, rest: list[str]) -> int:
    if not rest or rest[0] == "get":
        cmd_config_get(home)
        return 0
    if rest[0] == "set":
        return cmd_config_set(home, rest[1:])
    print("Usage: tq config [get | set k=v ...]")
    return 1


def _cmd_logs(home: Path, rest: list[str]) -> int:
    from tqdaemon.flagparse import FlagError, parse_flags

    if not rest:
        print("Usage: tq logs <project/task_id> [--bytes N] [--grep PATTERN] [--jsonl] [-f]")
        return 1
    key = rest[0]
    try:
        opts, _extra = parse_flags(
            rest[1:],
            bools=["jsonl", "follow"],
            values=["bytes", "grep"],
            aliases={"-f": "--follow"},
        )
    except FlagError:
        print("Usage: tq logs <project/task_id> [--bytes N] [--grep PATTERN] [--jsonl] [-f]")
        return 1
    max_bytes = None
    if opts["bytes"] is not None:
        try:
            max_bytes = int(str(opts["bytes"]))
        except ValueError:
            print("Usage: tq logs <project/task_id> [--bytes N]")
            return 1
    grep_pat = str(opts["grep"]) if opts["grep"] is not None else None
    use_jsonl = bool(opts["jsonl"])
    follow = bool(opts["follow"])
    if follow:
        if grep_pat or use_jsonl:
            print("tq logs: -f cannot be combined with --grep / --jsonl", file=sys.stderr)
            return 2
        from tqdaemon._cli_task import follow_log

        return follow_log(home, key, tail_bytes=max_bytes)
    if grep_pat or use_jsonl:
        return cmd_logs_extended(home, key, max_bytes=max_bytes, grep=grep_pat, jsonl=use_jsonl)
    return cmd_logs(home, key, max_bytes=max_bytes)


def _cmd_detect(home: Path, rest: list[str]) -> int:
    cmd_detect()
    return 0


def _cmd_port(home: Path, rest: list[str]) -> int:
    free, rest = _pop_flag(rest, "--free")
    bad = _reject_args("port [--free]", rest)
    if bad is not None:
        return bad
    from tqdaemon._cli_helpers import _web_port
    from tqdaemon.netutil import free_port

    print(free_port() if free else _web_port(home))
    return 0


def _cmd_doctor(home: Path, rest: list[str]) -> int:
    as_json, rest = _pop_flag(rest, "--json")
    check_torch, rest = _pop_flag(rest, "--torch")
    fix, rest = _pop_flag(rest, "--fix")
    dry_run, rest = _pop_flag(rest, "--dry-run")
    propose = fix or dry_run
    bad = _reject_args("doctor [--json] [--torch] [--fix|--dry-run]", rest)
    if bad is not None:
        return bad
    from tqdaemon.doctor_checks import propose_remediations, run_checks

    result = run_checks(home)
    proposals = propose_remediations(home, result["checks"]) if propose else []
    if propose:
        result = {**result, "remediations": proposals, "dry_run": True}
    if as_json:
        emit_json(result)
    else:
        if not propose:
            cmd_doctor(home, check_torch=check_torch)
        print("checks:")
        for c in result["checks"]:
            print(f"  [{c['level']:>4}] {c['name']}: {c['detail']}")
        if propose:
            print("remediations (dry-run; nothing applied):")
            if not proposals:
                print("  (none)")
            for p in proposals:
                print(f"  - [{p['id']}] {p['summary']}")
                if p.get("command"):
                    print(f"      → {p['command']}")
    return 0 if result["ok"] else 1


def _cmd_log(home: Path, rest: list[str]) -> int:
    # Daemon stdout ({home}/daemon.log). Distinct from `tq logs` (per-task).
    if rest and rest[0] in ("-h", "--help"):
        print("Usage: tq log [--bytes N] [--grep PATTERN]")
        print("Tail {TQDAEMON_HOME}/daemon.log (scheduler stdout).")
        print("For a task's output use: tq logs <project/task_id>")
        return 0
    vals, remaining = _parse_kv_flags(list(rest), {"--bytes": None, "--grep": None})
    if remaining and not all(a in ("-h", "--help") for a in remaining):
        print(f"Unknown argument: {remaining[0]}")
        print("Usage: tq log [--bytes N] [--grep PATTERN]")
        print("Hint: task logs are `tq logs <project/task_id>` (plural).")
        return 1
    max_bytes = None
    grep_pat = vals.get("--grep")
    if "--bytes" in vals:
        try:
            max_bytes = int(vals["--bytes"])
        except ValueError:
            print("Usage: tq log [--bytes N] [--grep PATTERN]")
            return 1
    return cmd_daemon_log(home, max_bytes=max_bytes, grep=grep_pat)


def _cmd_my_tasks(home: Path, rest: list[str]) -> int:
    project, rest2 = _pop_project(rest)
    operator = None
    i = 0
    while i < len(rest2):
        if rest2[i] == "--operator" and i + 1 < len(rest2):
            operator = rest2[i + 1]
            i += 2
        elif rest2[i].startswith("--operator="):
            operator = rest2[i].split("=", 1)[1]
            i += 1
        else:
            i += 1
    return cmd_my_tasks(home, operator, project)


def _cmd_capacity(home: Path, rest: list[str]) -> int:
    cmd_capacity(home)
    return 0


def _cmd_plan(home: Path, rest: list[str]) -> int:
    import json as _json

    from tqdaemon.db import open_db
    from tqdaemon.plan import build_plan

    as_json = "--json" in rest
    nums = [a for a in rest if a.isdigit()]
    db = _db(home)
    if not db.exists():
        print("No queue DB.")
        return 1
    conn = open_db(db, migrate=False)
    try:
        plan = build_plan(conn, limit=int(nums[0]) if nums else 20)
    finally:
        conn.close()
    if as_json:
        emit_json(plan)
        return 0
    print(f"running={plan['running']}  would_start={plan['would_start']}  (approximate: declared resources only)")
    for proj, b in sorted(plan.get("gpu_budget", {}).items()):
        print(
            f"  GPU budget {proj}: {b['used_hours']:.2f}/{b['limit_hours']:g} h today (UTC), {b['remaining_hours']:.2f} h left"
        )
    for e in plan["tasks"]:
        mark = f"START #{e['start_order']}" if e["verdict"] == "start" else "blocked"
        print(f"  {mark:<9} {e['project']}/{e['task_id']}  p={e['priority']}  {e['reason']}")
    return 0


def _cmd_report(home: Path, rest: list[str]) -> int:
    from tqdaemon.flagparse import FlagError, parse_flags

    usage = "Usage: tq report [host | usage] [--hygiene] [--days N] [--older-than 30d] [--project P] [--json]"
    try:
        opts, pos = parse_flags(
            rest,
            bools=["accuracy", "audit-projects", "hygiene", "json"],
            values=["project", "days", "from", "next", "older-than", "to"],
        )
    except FlagError:
        print(usage)
        return 1
    project = str(opts["project"]) if opts["project"] is not None else None
    if pos == ["usage"]:
        return cmd_report_usage(home, opts)
    if pos not in ([], ["host"]):
        print(usage)
        return 1
    days = 14 if pos else 7
    if opts["days"] is not None:
        try:
            days = int(str(opts["days"]))
        except ValueError:
            print(usage)
            return 1
    if pos:
        return cmd_report_host(home, days, as_json=bool(opts["json"]))
    older_than = 30.0
    if opts["older-than"] is not None:
        v = str(opts["older-than"])
        try:
            older_than = float(v[:-1]) if v.endswith("d") else float(v)
        except ValueError:
            print(usage)
            return 1
    audit = bool(opts["audit-projects"])
    hygiene = bool(opts["hygiene"])
    as_json = bool(opts["json"])
    if audit:
        return cmd_audit_projects(home)
    if hygiene:
        return _cmd_hygiene_impl(home, project=project, days=days, older_than=older_than, as_json=as_json)
    cmd_report(home, project, days)
    return 0


def _cmd_hygiene(home: Path, rest: list[str]) -> int:
    """tq hygiene — alias for tq report --hygiene."""
    return _cmd_report(home, ["--hygiene", *rest])


def _cmd_hygiene_impl(
    home: Path,
    *,
    project: str | None,
    days: int,
    older_than: float,
    as_json: bool,
) -> int:
    from tqdaemon.db import open_db
    from tqdaemon.hygiene import build_hygiene_report

    db = _db(home)
    if not db.exists():
        print("No queue DB.")
        return 1
    conn = open_db(db, migrate=False)
    try:
        rep = build_hygiene_report(conn, project=project, days=days, older_than_days=older_than)
    finally:
        conn.close()
    if as_json:
        emit_json(rep, indent=None)
        return 0
    churn = rep["churn"]
    print(f"hygiene days={rep['days']} since={rep['since']} project={rep['project'] or '*'}")
    print(
        f"added={churn['tasks_added']} ({churn['tasks_added_per_day_avg']}/day)  "
        f"runs={churn['runs_started']} ({churn['runs_started_per_day_avg']}/day)  "
        f"reruns={churn['reruns_started']}"
    )
    print(f"runs_by_status: {churn['runs_by_status']}")
    if rep["multi_use"]:
        print(f"multi_use (keep): {len(rep['multi_use'])}")
        for m in rep["multi_use"][:10]:
            print(
                f"  {m['project']}/{m['task_id']}  completed={m['completed_runs']}  span_d={m['completed_span_days']}"
            )
    if rep["flaky"]:
        print(f"flaky (review): {len(rep['flaky'])}")
        for m in rep["flaky"][:10]:
            print(f"  {m['project']}/{m['task_id']}  total={m['total_runs']} completed={m['completed_runs']}")
    if rep["archive_proposals"]:
        print("archive_proposals (dry-run until approved):")
        for p in rep["archive_proposals"]:
            print(
                f"  {p['project']}: archivable={p['archivable_count']} "
                f"skip_multi={p['skipped_multi_use_count']} skip_yaml={p['skipped_shared_yaml_count']}"
            )
            print(f"    {p['dry_run_command']}")
    else:
        print("archive_proposals: none")
    return 0


def _cmd_diagnose(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq diagnose <project/task_id>")
        return 1
    return cmd_diagnose(home, rest[0])


def _cmd_hint(home: Path, rest: list[str]) -> int:
    usage = "Usage: tq hint show <project/task_id> | tq hint reset <project/task_id> [--run N]"
    if len(rest) == 2 and rest[0] == "show":
        return cmd_hint_show(home, rest[1])
    if len(rest) < 2 or rest[0] != "reset":
        print(usage)
        return 1
    run_id: int | None = None
    if "--run" in rest:
        i = rest.index("--run")
        try:
            run_id = int(rest[i + 1])
        except (IndexError, ValueError):
            print(usage)
            return 1
    return cmd_hint_reset(home, rest[1], run_id=run_id)


def _cmd_project(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_project import cmd_project_alias, cmd_project_rename
    from tqdaemon.flagparse import FlagError, parse_flags

    usage = "Usage: tq project rename <old> <new> [--dry-run] [--no-alias] | tq project alias [list | rm <old>]"
    if rest[:1] == ["alias"]:
        return cmd_project_alias(home, rest[1:])
    if rest[:1] != ["rename"]:
        print(usage)
        return 1
    try:
        opts, pos = parse_flags(rest[1:], bools=["dry-run", "no-alias"])
    except FlagError:
        print(usage)
        return 1
    if len(pos) != 2:
        print(usage)
        return 1
    return cmd_project_rename(home, pos[0], pos[1], dry_run=bool(opts["dry-run"]), alias=not opts["no-alias"])


def _cmd_lease(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_lease import cmd_lease

    return cmd_lease(home, rest)


def _cmd_gpu(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_lease import cmd_gpu

    return cmd_gpu(home, rest)


def _cmd_explain(home: Path, rest: list[str]) -> int:
    """tq explain <error_code|project/task> — catalog code or task RCA (why + diagnose)."""
    if not rest or rest[0] in ("-h", "--help"):
        print("Usage: tq explain <error_code>")
        print("       tq explain <project/task_id> [--json]")
        print("Example: tq explain tq.block.deps")
        print("Example: tq explain myproject/train")
        return 0 if rest and rest[0] in ("-h", "--help") else 1
    target = rest[0].strip()
    as_json = "--json" in rest

    # Task key: project/task (not a dotted tq.* code)
    if "/" in target and not target.startswith("tq."):
        from tqdaemon.config import db_path
        from tqdaemon.db import open_db
        from tqdaemon.diagnose import build_diagnose
        from tqdaemon.why import explain_task, format_explanation

        if target.count("/") != 1 or not target.split("/", 1)[0] or not target.split("/", 1)[1]:
            print("Usage: tq explain <project/task_id>", file=sys.stderr)
            return 2
        project, task_id = target.split("/", 1)
        dbp = db_path(home)
        if not dbp.is_file():
            print("No queue database yet.", file=sys.stderr)
            return 1
        conn = open_db(dbp, migrate=False)
        try:
            why = explain_task(conn, project, task_id)
            diag = build_diagnose(conn, project, task_id, home=home, log_tail_lines=20)
        finally:
            conn.close()
        if as_json:
            emit_json(
                {
                    "kind": "task",
                    "why": why,
                    "diagnose": {
                        "error_description": diag.get("error_description"),
                        "last_run": diag.get("last_run"),
                        "task": diag.get("task"),
                    },
                }
            )
            return 0 if why.get("ok") else 1
        print(format_explanation(why))
        task = diag.get("task") or {}
        err = task.get("last_error_code") if isinstance(task, dict) else None
        if err:
            print(
                f"  last_error: {err}"
                + (f" — {diag.get('error_description')}" if diag.get("error_description") else "")
            )
        last = diag.get("last_run") or {}
        if last:
            bits = [f"run #{last.get('run_id')}", str(last.get("status") or "")]
            if last.get("exit_code") is not None:
                bits.append(f"exit {last['exit_code']}")
            print(f"  last_run: {' · '.join(b for b in bits if b)}")
        return 0 if why.get("ok") else 1

    code = target
    from tqdaemon import errors as tqerr

    desc = tqerr.describe(code)
    known = code in tqerr.all_codes()
    cat = None
    try:
        cat = tqerr.classify_error(code, None, None)
    except Exception:  # noqa: BLE001 - error classification is advisory
        cat = None
    if as_json:
        emit_json({"kind": "code", "code": code, "known": known, "description": desc, "category": cat})
        return 0 if known else 1
    if not known:
        print(f"{code}: unknown code (not in tqdaemon.errors catalog)", file=sys.stderr)
        if desc and desc != code:
            print(desc)
        return 1
    print(f"{code}: {desc}")
    if cat:
        print(f"category: {cat}")
    return 0


def _cmd_metrics(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq metrics <project/task_id> [--json] [--samples N]")
        return 1
    as_json = "--json" in rest
    samples = 60
    samples_raw, rest = _pop_value(list(rest), "--samples")
    if samples_raw is not None:
        try:
            samples = int(samples_raw)
        except ValueError:
            print("Usage: tq metrics <project/task_id> [--json] [--samples N]  (N must be an integer)")
            return 1
    return cmd_metrics(home, rest[0], as_json=as_json, samples=samples)


def _cmd_export(home: Path, rest: list[str]) -> int:
    with_logs = "--with-logs" in rest
    with_token = "--with-token" in rest
    dest = next((a for a in rest if not a.startswith("--")), None)
    return cmd_export(home, dest, with_logs=with_logs, with_token=with_token)


def _cmd_import(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq import <path.tar.gz> [--force]")
        return 1
    force = "--force" in rest
    archive = next((a for a in rest if not a.startswith("--")), None)
    if not archive:
        print("Usage: tq import <path.tar.gz> [--force]")
        return 1
    return cmd_import(home, archive, force=force)


def _cmd_token(home: Path, rest: list[str]) -> int:
    if not rest or rest[0] != "generate":
        print("Usage: tq token generate")
        return 1
    cmd_token_generate(home)
    return 0


def _cmd_validate(home: Path, rest: list[str]) -> int:
    fix = False
    deep = False
    as_json = False
    project: str | None = None
    path: str | None = None
    usage = "Usage: tq validate [--fix] [--deep] [--json] [--project P] [path.yaml]"
    args = list(rest)
    while args:
        a = args.pop(0)
        if a == "--fix":
            fix = True
        elif a == "--deep":
            deep = True
        elif a == "--json":
            as_json = True
        elif a == "--project":
            if not args:
                print(usage)
                return 2
            project = args.pop(0)
        elif a.startswith("-"):
            print(usage)
            return 1
        elif path is None:
            path = a
        else:
            print(usage)
            return 1
    if deep and path:
        print("tq validate --deep checks all registered projects; omit the path")
        return 1
    if project and path:
        print("tq validate: --project and a file path are alternatives")
        return 1
    return cmd_validate(home, path, fix=fix, deep=deep, as_json=as_json, project=project)


def _cmd_mcp(home: Path, rest: list[str]) -> int:
    return cmd_mcp(home)


def _cmd_resync(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_project import cmd_resync

    if not rest or rest[0].startswith("--"):
        print("Usage: tq resync <project> [--worker <id>] [--all-workers]")
        return 1
    project = rest[0]
    from tqdaemon.flagparse import FlagError, parse_flags

    try:
        opts, _ = parse_flags(rest[1:], bools=["all-workers"], values=["worker"])
    except FlagError:
        opts = {"worker": None, "all-workers": False}
    return cmd_resync(home, project, worker_id=opts["worker"], all_workers=bool(opts["all-workers"]))  # type: ignore[arg-type]


def _cmd_init(home: Path, rest: list[str]) -> int:
    usage = "tq init [NAME] [--root DIR] [--template NAME]"
    try:
        opts, pos = parse_flags(rest, bools=("list-templates",), values=("root", "template"))
    except FlagError as exc:
        print(f"Error: {exc}. Usage: {usage}")
        return 2
    if opts.get("list-templates"):
        for tid in list_templates():
            print(tid)
        return 0
    if len(pos) > 1 or (pos and str(pos[0]).startswith("-")):
        print(f"Usage: {usage}")
        return 2
    template = opts.get("template")
    if template and template not in TEMPLATES:
        print(f"Error: unknown template {template!r}. Choose one of: {', '.join(list_templates())}")
        return 2
    try:
        name, queue_dir = register(home, Path(opts["root"] or Path.cwd()), pos[0] if pos else None)
    except InitError as exc:
        print(f"Error: {exc}")
        return 1
    print(f"Registered project {name!r}; queue folder {queue_dir}")
    if template:
        root = Path(opts["root"] or Path.cwd()).resolve()
        written = apply_template(root, template)
        for path in written:
            print(f"Template {template!r}: wrote {path}")
        if not written:
            print(f"Template {template!r}: files already present (skipped)")
        print(f"Edit YAML under {queue_dir}, set enabled: true, then tq sync")
    print(f"Next: tq start   then   tq run --project {name} -- <command>   (see tq status)")
    return 0


def _cmd_projects(home: Path, rest: list[str]) -> int:
    validate = bool(rest and rest[0] == "validate")
    return cmd_projects(home, validate=validate)


def _cmd_set(home: Path, rest: list[str]) -> int:
    return cmd_set(home, rest)


def _cmd_limits(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_project import cmd_limits

    return cmd_limits(home, rest)


def _cmd_bundle(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq bundle <project>")
        return 1
    return cmd_bundle(home, rest[0])


def _worker_service_cmd(home: Path, rest: list[str]) -> int:
    """tq worker install-service|uninstall-service [--worker-id ID] [--home DIR] (id defaults from worker.yaml)."""
    verb = rest[0]
    from tqdaemon.flagparse import FlagError, parse_flags

    try:
        opts, _ = parse_flags(rest[1:], values=["worker-id", "home"])
    except FlagError:
        opts = {"worker-id": None, "home": None}
    worker_id_arg = opts["worker-id"]
    home_arg = Path(str(opts["home"])) if opts["home"] else home
    if not worker_id_arg:
        conf_p = home_arg / "worker.yaml"
        if conf_p.is_file():
            import yaml as _yaml

            try:
                _wconf = _yaml.safe_load(conf_p.read_text(encoding="utf-8")) or {}
                worker_id_arg = _wconf.get("worker_id")
            except (OSError, AttributeError, _yaml.YAMLError):
                pass
    if not worker_id_arg:
        print(f"Usage: tq worker {verb} --worker-id <id>", file=sys.stderr)
        return 2
    from tqdaemon import worker as _worker

    fn = _worker.install_worker_service if verb == "install-service" else _worker.uninstall_worker_service
    return int(fn(home_arg, worker_id_arg) or 0)


def _worker_flags(rest: list[str], *, values: tuple[str, ...]) -> tuple[dict[str, object], list[str]] | None:
    """Parse ``tq worker <sub>`` flags; unknown ``--x`` tokens are ignored (as the old loops did)."""
    from tqdaemon.flagparse import FlagError, parse_flags

    try:
        opts, pos = parse_flags(rest, values=values)
    except FlagError as exc:
        print(f"Error: {exc}")
        return None
    return opts, [x for x in pos if not x.startswith("--")]


def _worker_sync_cmd(home: Path, rest: list[str]) -> int:
    # tq worker sync [<worker_id>] [--master <url>] [--token T]; worker_id may precede or follow flags.
    parsed = _worker_flags(rest[1:], values=("master", "token"))
    if parsed is None:
        return 1
    opts, pos = parsed
    worker_id = pos[0] if pos else None
    if not worker_id:
        print("Usage: tq worker sync <worker_id> [--master <url>] [--token T]")
        return 1
    token = opts["token"] or os.environ.get("TQ_AUTH_TOKEN")
    return cmd_worker_sync(home, worker_id, master_url=opts["master"] or None, auth_token=token)


def _worker_doctor_cmd(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_worker import cmd_worker_doctor

    parsed = _worker_flags(rest[1:], values=("master",))
    if parsed is None:
        return 1
    return cmd_worker_doctor(home, master_url=parsed[0]["master"] or None)


def _worker_rotate_cmd(home: Path, rest: list[str]) -> int:
    parsed = _worker_flags(rest[1:], values=("master", "token"))
    if parsed is None:
        return 1
    opts = parsed[0]
    token = opts["token"] or os.environ.get("TQ_AUTH_TOKEN")
    return cmd_worker_rotate_credential(home, master_url=opts["master"] or None, auth_token=token)


def _worker_config_master_cmd(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_worker import cmd_worker_config_master
    from tqdaemon.flagparse import FlagError, parse_flags

    try:
        opts, _ = parse_flags(rest[1:], bools=("remote-only",), values=("host", "out", "port"))
    except FlagError as exc:
        print(f"Error: {exc}")
        return 1
    if not opts["host"]:
        print("Usage: tq worker config-master --host <ip-or-hostname> [--out path] [--port N]")
        return 1
    out = Path(str(opts["out"])) if opts["out"] else None
    port = int(str(opts["port"])) if opts["port"] else None
    return cmd_worker_config_master(
        home, host=str(opts["host"]), out=out, remote_only=bool(opts["remote-only"]), port=port
    )


def _worker_setup_cmd(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_worker import cmd_worker_setup_from_join

    parsed = _worker_flags(rest[1:], values=("master", "worker-id", "token", "from"))
    if parsed is None:
        return 1
    opts = parsed[0]
    worker_id = str(opts["worker-id"]) if opts["worker-id"] else None
    if opts["from"]:
        return cmd_worker_setup_from_join(home, Path(str(opts["from"])), worker_id)
    if not opts["master"]:
        print("Usage: tq worker setup --from <join.yaml> [--worker-id <id>]")
        print("   or: tq worker setup --master <url> [--worker-id <id>] [--token T]")
        return 1
    token = opts["token"] or os.environ.get("TQ_AUTH_TOKEN")
    cmd_worker_setup(home, str(opts["master"]), worker_id, auth_token=token)
    return 0


def _worker_start_cmd(home: Path, rest: list[str]) -> int:
    parsed = _worker_flags(rest, values=("master", "worker-id", "token"))
    if parsed is None:
        return 1
    opts = parsed[0]
    master_url = str(opts["master"]) if opts["master"] else None
    worker_id = str(opts["worker-id"]) if opts["worker-id"] else None
    auth_token = (str(opts["token"]) if opts["token"] else None) or os.environ.get("TQ_AUTH_TOKEN")
    if not master_url or not worker_id:
        conf_p = home / "worker.yaml"
        if conf_p.is_file():
            import yaml

            try:
                conf = yaml.safe_load(conf_p.read_text(encoding="utf-8")) or {}
                if not master_url:
                    master_url = conf.get("master_url")
                if not worker_id:
                    worker_id = conf.get("worker_id")
                if not auth_token:
                    auth_token = conf.get("auth_token")
            except (OSError, AttributeError, yaml.YAMLError):
                pass

    if not master_url or not worker_id:
        print("Usage: tq worker --master <url> --worker-id <id> [--token T]")
        print("Or run `tq worker setup --master <url> [--worker-id <id>]` first to save configuration.")
        return 1
    cmd_worker_start(home, master_url, worker_id, auth_token=auth_token)
    return 0


def _worker_remove_cmd(home: Path, rest: list[str]) -> int:
    if len(rest) < 2:
        print("Usage: tq worker remove <worker_id>")
        return 1
    return cmd_worker_remove(home, rest[1])


def _worker_set_trust_cmd(home: Path, rest: list[str]) -> int:
    if len(rest) < 3:
        print("Usage: tq worker set-trust <worker_id> <tier>")
        return 1
    return cmd_worker_set_trust(home, rest[1], rest[2])


def _worker_outbox_cmd(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_worker import cmd_worker_outbox

    return cmd_worker_outbox(home, clear_quarantine="--clear-quarantine" in rest)


def _worker_why_cmd(home: Path, rest: list[str]) -> int:
    """tq worker why <worker_id> <project/task_id> [--json]"""
    args = [a for a in rest[1:] if a != "--json"]
    as_json = "--json" in rest
    if len(args) < 2 or "/" not in args[1]:
        print("Usage: tq worker why <worker_id> <project/task_id> [--json]")
        return 2
    worker_id, ref = args[0], args[1]
    project, task_id = ref.split("/", 1)
    dbp = _db(home)
    if not dbp.is_file():
        print("No queue database yet.", file=sys.stderr)
        return 1
    from tqdaemon.db import open_db

    conn = open_db(dbp, migrate=False)
    try:
        result = diagnose_worker_accept(conn, worker_id, project, task_id)
    finally:
        conn.close()
    if as_json:
        import json

        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        status = "can accept" if result.get("can_accept") else "cannot accept"
        print(f"{worker_id} {status} {project}/{task_id} (health={result.get('health')})")
        for b in result.get("blockers") or []:
            gate = b.get("gate") or "?"
            reason = b.get("reason") or ""
            code = b.get("code") or ""
            suffix = f" [{code}]" if code else ""
            print(f"  - {gate}: {reason}{suffix}")
    if not result.get("ok"):
        return 1
    return 0 if result.get("can_accept") else 1


_WORKER_SUBCOMMANDS = {
    "list": lambda home, rest: cmd_worker_list(home),
    "sync": _worker_sync_cmd,
    "remove": _worker_remove_cmd,
    "outbox": _worker_outbox_cmd,
    "doctor": _worker_doctor_cmd,
    "why": _worker_why_cmd,
    "install-service": lambda home, rest: _worker_service_cmd(home, rest),
    "uninstall-service": lambda home, rest: _worker_service_cmd(home, rest),
    "build-wheel": lambda home, rest: cmd_worker_build_wheel(home),
    "rotate-credential": _worker_rotate_cmd,
    "set-trust": _worker_set_trust_cmd,
    "config-master": _worker_config_master_cmd,
    "setup": _worker_setup_cmd,
}


def _cmd_worker(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq worker [list | remove <id> | setup --master <url> | --master <url> --worker-id <id>]")
        return 1
    handler = _WORKER_SUBCOMMANDS.get(rest[0])
    if handler is not None:
        return handler(home, rest)
    return _worker_start_cmd(home, rest)


def _cmd_group(home: Path, rest: list[str]) -> int:
    if len(rest) < 3:
        print("Usage: tq group <list|stop|retry> <project> <group_name>")
        return 1
    return cmd_group(home, rest[0], rest[1], rest[2])


def _cmd_suite(home: Path, rest: list[str]) -> int:
    if len(rest) < 2:
        print("Usage: tq suite <enable|disable|retry> <suite_name>")
        return 1
    return cmd_suite(home, rest[0], rest[1])


def _cmd_deps(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq deps <project[/task_id]> [--mermaid]\n       tq deps [project] --dead [--drop]")
        return 1
    dead, rest = _pop_flag(list(rest), "--dead")
    drop, rest = _pop_flag(rest, "--drop")
    if dead:
        return cmd_dead_deps(home, rest[0] if rest else None, drop=drop)
    use_mermaid, rest2 = _pop_flag(list(rest), "--mermaid")
    return cmd_deps(home, rest2[0] if rest2 else rest[0], mermaid=use_mermaid)


def _cmd_tail(home: Path, rest: list[str]) -> int:
    from tqdaemon.flagparse import FlagError, parse_flags

    usage = "Usage: tq tail <project/task_id> [--last N]"
    if not rest:
        print(usage)
        return 1
    try:
        opts, pos = parse_flags(rest, values=["last"])
    except FlagError:
        print(usage)
        return 1
    key = next((a for a in pos if not a.startswith("-")), None)
    if not key:
        print(usage)
        return 1
    last_n: int | None = None
    if opts["last"] is not None:
        try:
            last_n = int(str(opts["last"]))
        except ValueError:
            print(usage)
            return 1
        if last_n < 0:
            print("Error: --last N must be >= 0")
            return 1
    return cmd_tail(home, key, last_n=last_n)


def _cmd_result(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq result <project/task_id>")
        return 1
    return cmd_result(home, rest[0])


def _cmd_tag(home: Path, rest: list[str]) -> int:
    if len(rest) < 2:
        print("Usage: tq tag <add|remove|list> <project/task_id> [tag ...]")
        return 1
    tag_action = rest[0]
    tag_key = rest[1]
    tag_values = rest[2:]
    return cmd_tag(home, tag_action, tag_key, tag_values)


def _cmd_watch(home: Path, rest: list[str]) -> int:
    iv = 2.0
    iv_raw, rest = _pop_value(list(rest), "--interval")
    if iv_raw is not None:
        try:
            iv = float(iv_raw)
        except ValueError:
            print("Usage: tq watch [--interval N]  (N must be a number)")
            return 1
    if rest:
        print(f"Unknown argument: {rest[0]}")
        return 1
    return cmd_watch(home, interval=iv)


def _cmd_fair_share(home: Path, rest: list[str]) -> int:
    return cmd_fair_share(home)


def _cmd_sleep(home: Path, rest: list[str]) -> int:
    project, rest2 = _pop_project(rest)
    if not rest2 and not project:
        print("Usage: tq sleep <project/task_id> [--project P]")
        return 1
    key = rest2[0] if rest2 else ""
    return cmd_sleep(home, key, project)


def _cmd_wake(home: Path, rest: list[str]) -> int:
    project, rest2 = _pop_project(rest)
    if not rest2 and not project:
        print("Usage: tq wake <project/task_id> [--project P]")
        return 1
    key = rest2[0] if rest2 else ""
    return cmd_wake(home, key, project)


def _cmd_wait(home: Path, rest: list[str]) -> int:
    from tqdaemon.flagparse import FlagError, parse_flags

    usage = (
        "Usage: tq wait [project/task_id ...] [--project P] [--suite S] [--group G] "
        "[--tag T]... [--mine | --started-by OP] [--downstream project/root] [--any] "
        "[--timeout SEC] [--poll SEC] [--json] [--raw-exit]"
    )
    try:
        opts, keys = parse_flags(
            rest,
            bools=["mine", "any", "json", "raw-exit"],
            values=["timeout", "poll", "project", "suite", "group", "started-by", "downstream"],
            repeat=["tag"],
        )
    except FlagError:
        print(usage)
        return 3
    if any(a.startswith("--") for a in keys):
        print(usage)
        return 3
    sel: dict = {}
    for flag, key in (
        ("project", "project"),
        ("suite", "suite"),
        ("group", "group"),
        ("started-by", "started_by"),
        ("downstream", "downstream_of"),
    ):
        if opts[flag] is not None:
            sel[key] = str(opts[flag])
    tags = list(opts["tag"])  # type: ignore[arg-type]
    if tags:
        sel["tags"] = tags
    if opts["mine"]:
        op = (os.environ.get("TQ_OPERATOR") or "").strip()
        if not op:
            print("--mine requires TQ_OPERATOR", file=sys.stderr)
            return 3
        sel["started_by"] = op
    timeout_val: float | None = None
    if opts["timeout"] is not None:
        try:
            timeout_val = float(str(opts["timeout"]))
        except ValueError:
            print(usage)
            return 3
    poll = 5.0
    if opts["poll"] is not None:
        try:
            poll = float(str(opts["poll"]))
        except ValueError:
            print(usage)
            return 3
    if not keys and not sel:
        print(usage)
        return 3
    return cmd_wait(
        home,
        keys,
        timeout_sec=timeout_val,
        mode="any" if opts["any"] else "all",
        selectors=sel,
        as_json=bool(opts["json"]),
        raw_exit=bool(opts["raw-exit"]),
        poll_sec=poll,
    )


def _cmd_master_status(home: Path, rest: list[str]) -> int:
    return cmd_master_status(home)


def _cmd_master_migrate(home: Path, rest: list[str]) -> int:
    if not rest:
        print("Usage: tq master-migrate <target_url>  (e.g. http://192.168.1.x:8765)")
        return 1
    from tqdaemon._cli_admin import cmd_master_migrate

    return cmd_master_migrate(home, rest[0])


def _wait_usage_project(rest: list[str]) -> str:
    """Project a ``tq wait`` targets: the single project of all keys/selectors, ``(multi)`` if several."""
    from tqdaemon.flagparse import FlagError, parse_flags

    try:
        opts, keys = parse_flags(
            rest,
            bools=["mine", "any", "json", "raw-exit"],
            values=["timeout", "poll", "project", "suite", "group", "started-by", "downstream"],
            repeat=["tag"],
        )
    except FlagError:
        return ""
    projects: set[str] = set()
    if opts["project"] is not None:
        projects.add(str(opts["project"]))
    down = opts["downstream"]
    if down is not None and "/" in str(down):
        projects.add(str(down).split("/", 1)[0])
    for a in keys:
        if "/" in a:
            projects.add(a.split("/", 1)[0])
    if len(projects) > 1:
        return "(multi)"
    return next(iter(projects), "")


def _cli_usage_error_code(cmd: str, rest: list[str], rc: object) -> str:
    """``error_code`` for a CLI call. ``tq wait`` exit 1/2 are outcomes (``wait.*``), not errors."""
    if not rc:
        return ""
    if cmd == "wait":
        if "--raw-exit" in rest:
            return {124: "wait.timeout", 125: "wait.daemon_down"}.get(int(str(rc)), "wait.task_failed")
        if rc == 1:
            return "wait.task_failed"
        if rc == 2:
            return "wait.timeout"
        if rc == 4:
            return "wait.daemon_down"
    return f"exit.{rc}"


def _record_cli_call(home: Path, cmd: str, rest: list[str], t0: float, rc: object) -> None:
    """Count one top-level ``tq`` invocation in api_usage (name + timing only). Fail-open."""
    import time as _t

    if cmd in ("mcp", "health"):  # mcp counts its own tool calls; health is a status-line poll
        return
    try:
        from tqdaemon import __version__
        from tqdaemon.db import open_db
        from tqdaemon.usage_track import record_direct

        db_path = _db(home)
        if not db_path.exists():
            return
        project = ""
        for j, a in enumerate(rest):
            if a == "--project" and j + 1 < len(rest):
                project = rest[j + 1]
            elif a.startswith("--project="):
                project = a.split("=", 1)[1]
        if cmd == "wait":
            project = _wait_usage_project(rest)
        conn = open_db(db_path, migrate=False)
        # Usage counting must never stall a command's exit behind the daemon's write lock
        # (the default 30 s busy wait did, under load): give up after 200 ms.
        conn.execute("PRAGMA busy_timeout=200")
        try:
            record_direct(
                conn,
                "cli",
                f"tq {cmd}",
                client=f"tq-cli/{__version__}",
                operator=os.environ.get("TQ_OPERATOR") or "",
                project=project,
                ms=(_t.monotonic() - t0) * 1000.0,
                error_code=_cli_usage_error_code(cmd, rest, rc),
            )
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - usage tracking is best-effort
        _log.debug("usage tracking failed", exc_info=True)


def _cmd_agents(home: Path, rest: list[str]) -> int:
    """Usage analytics: interaction counters + task provenance outcomes."""
    import json as _json

    from tqdaemon.agent_stats import agent_usage, format_table
    from tqdaemon.db import open_db
    from tqdaemon.flagparse import FlagError, parse_flags

    usage = (
        "Usage: tq agents [--days N] [--by dims] [--task-by dims] [--project P] "
        "[--channel C] [--operator O] [--limit N] [--json]"
    )
    try:
        parsed, pos = parse_flags(
            rest,
            bools=["json"],
            values=["days", "by", "task-by", "project", "channel", "operator", "limit"],
        )
    except FlagError:
        print(usage)
        return 1
    if pos:
        print(usage)
        return 1
    opts: dict = {"days": 7}
    as_json = bool(parsed["json"])
    for flag, key in (
        ("days", "days"),
        ("by", "by"),
        ("task-by", "task_by"),
        ("project", "project"),
        ("channel", "channel"),
        ("operator", "operator"),
        ("limit", "limit"),
    ):
        val = parsed[flag]
        if val is None:
            continue
        s = str(val)
        opts[key] = int(s) if key in ("days", "limit") and s.isdigit() else s
    db_path = _db(home)
    if not db_path.exists():
        print("No queue DB.", file=sys.stderr)
        return 1
    conn = open_db(db_path, migrate=False)
    try:
        data = agent_usage(conn, **opts)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        conn.close()
    if as_json:
        emit_json(data)
        return 0
    print(format_table(data["usage"], f"Interactions, last {data['days']}d"))
    print()
    print(format_table(data["tasks"], f"Task submissions, last {data['days']}d"))
    if not data["tracking_enabled"]:
        print("\n(usage_tracking=0: interaction counters are not being recorded)")
    return 0


def _cmd_health(home: Path, rest: list[str]) -> int:
    """Red / amber / green verdict (tqdaemon.health). Exit 0 green, 1 amber, 2 red.

    ``--deps`` prints the dependency / attention report instead (``_cli_admin.cmd_health``).
    """
    import json as _json

    from tqdaemon.db import open_db
    from tqdaemon.health import compute_health, format_line, http_answers, read_ack, write_ack

    if "--deps" in rest:
        from tqdaemon._cli_admin import cmd_health

        project, rest2 = _pop_project([a for a in rest if a != "--deps"])
        as_json, rest2 = _pop_flag(rest2, "--json")
        if rest2:
            print("Usage: tq health --deps [--project P] [--json]")
            return 3
        return cmd_health(home, project, as_json=as_json)
    unknown = [a for a in rest if a not in ("--line", "--plain", "--json", "--ack")]
    if unknown:
        print("Usage: tq health [--line] [--plain] [--json] [--ack] | tq health --deps [--project P] [--json]")
        return 3
    if "--ack" in rest:
        ack_at = write_ack(home, os.environ.get("TQ_OPERATOR"))
        print(f"Acknowledged failures up to {ack_at}.")
    db_path = _db(home)
    if not db_path.exists():
        print("No queue DB.", file=sys.stderr)
        return 3
    conn = open_db(db_path, migrate=False)
    try:
        daemon_up = _daemon_running(home) is not None
        health = compute_health(
            conn, ack_at=read_ack(home), daemon_up=daemon_up, http_up=http_answers(home) if daemon_up else None
        )
    finally:
        conn.close()
    plain = "--plain" in rest
    if not plain:
        try:  # emoji on a cp1252 pipe (Windows status lines) would raise
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            plain = True
    if "--json" in rest:
        emit_json(health, ensure_ascii=plain)
    elif "--line" in rest:
        print(format_line(health, icons=not plain, color=plain and sys.stdout.isatty()))
        return 0  # status-line hosts may hide the output of a failing command
    else:
        print(format_line(health, icons=not plain, color=plain and sys.stdout.isatty()))
        for title, kind in (("New failures", "new_failed"), ("Frozen", "frozen"), ("Interrupted", "interrupted")):
            if health[kind]:
                more = health["counts"][kind] - len(health[kind])
                print(f"  {title}: {', '.join(health[kind])}" + (f" (+{more} more)" if more > 0 else ""))
        if health["counts"]["new_failed"]:
            print("  Triage with `tq status` / `tq diagnose <key>`; `tq health --ack` turns red into amber.")
    return {"green": 0, "amber": 1, "red": 2}[health["level"]]


def _cmd_usage(home: Path, rest: list[str]) -> int:
    import json as _json
    import time as _time

    path = home / "usage.jsonl"
    if not path.exists():
        print("No usage recorded yet.")
        return 0
    counts: dict[str, int] = {}
    last_seen: dict[str, int] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                e = _json.loads(line)
                c = e.get("cmd", "?")
                counts[c] = counts.get(c, 0) + 1
                ts = e.get("ts", 0)
                if ts > last_seen.get(c, 0):
                    last_seen[c] = ts
            except (ValueError, AttributeError, TypeError):
                pass
    print(f"{'command':<20} {'uses':>6}  last seen")
    print("-" * 46)
    for c, n in sorted(counts.items(), key=lambda x: -x[1]):
        ago = int(_time.time()) - last_seen.get(c, 0)
        if ago < 3600:
            when = f"{ago // 60}m ago"
        elif ago < 86400:
            when = f"{ago // 3600}h ago"
        else:
            when = f"{ago // 86400}d ago"
        print(f"  {c:<18} {n:>6}  {when}")
    return 0


def _cmd_prune(home: Path, rest: list[str]) -> int:
    from tqdaemon._cli_prune import cmd_prune

    apply = "--apply" in rest
    verbose = "--verbose" in rest or "-v" in rest
    return cmd_prune(home, dry_run=not apply, verbose=verbose)


def _cmd_clone(home: Path, rest: list[str]) -> int:
    """tq clone <project/task_id> <new_task_id> [--set key=value ...] — new task from an existing one."""
    sets: list[str] = []
    while True:
        val, rest = _pop_value(rest, "--set")
        if val is None:
            break
        sets.append(val)
    if len(rest) != 2 or "/" not in rest[0]:
        print("Usage: tq clone <project/task_id> <new_task_id> [--set key=value ...]", file=sys.stderr)
        return 2
    from tqdaemon.clone import clone_task_yaml, parse_set_args
    from tqdaemon.config import db_path, load_projects
    from tqdaemon.db import open_db

    project, task_id = rest[0].split("/", 1)
    if not db_path(home).is_file():
        print("No queue database yet.", file=sys.stderr)
        return 1
    conn = open_db(db_path(home), migrate=False)
    try:
        dest = clone_task_yaml(conn, load_projects(home), project, task_id, rest[1], parse_set_args(sets))
    except (ValueError, KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(f"Wrote {dest}. It is queued on the next sync (tq sync, or within one scheduler tick).")
    return 0


def _cmd_top(home: Path, rest: list[str]) -> int:
    """tq top [--once] [--json] — live view of running tasks pushed by the daemon (Ctrl+C to exit)."""
    once, rest = _pop_flag(rest, "--once")
    as_json, rest = _pop_flag(rest, "--json")
    bad = _reject_args("top [--once] [--json]", rest)
    if bad is not None:
        return bad
    from tqdaemon.top import run_top

    return run_top(home, once=once, as_json=as_json)


def _cmd_diff(home: Path, rest: list[str]) -> int:
    """tq diff <run_a> <run_b> | <project/task_id> [--json] — compare two runs field by field."""
    as_json, rest = _pop_flag(rest, "--json")
    by_task = len(rest) == 1 and "/" in rest[0]
    if not by_task and (len(rest) != 2 or not all(a.isdigit() for a in rest)):
        print("Usage: tq diff <run_a> <run_b> | <project/task_id> [--json]", file=sys.stderr)
        return 2
    from tqdaemon.db import open_ro
    from tqdaemon.run_diff import diff_runs, last_two_runs, render_diff

    dbp = _db(home)
    if not dbp.exists():
        print(f"No queue DB at {dbp}", file=sys.stderr)
        return 3
    conn = open_ro(dbp)  # a diagnostic must never migrate the live DB
    try:
        a, b = last_two_runs(conn, *rest[0].split("/", 1)) if by_task else (int(rest[0]), int(rest[1]))
        d = diff_runs(conn, a, b)
    except LookupError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    finally:
        conn.close()
    if as_json:
        emit_json(d)
    else:
        print(render_diff(d))
    return 0


def _cmd_why(home: Path, rest: list[str]) -> int:
    """tq why <project/task_id> [--json] — why a task is (not) running."""
    as_json, rest = _pop_flag(rest, "--json")
    if len(rest) != 1 or "/" not in rest[0]:
        print("Usage: tq why <project/task_id> [--json]", file=sys.stderr)
        return 2
    from tqdaemon.config import db_path
    from tqdaemon.db import open_db
    from tqdaemon.why import explain_task, format_explanation

    if not db_path(home).is_file():
        print("No queue database yet.", file=sys.stderr)
        return 1
    project, task_id = rest[0].split("/", 1)
    conn = open_db(db_path(home), migrate=False)
    try:
        info = explain_task(conn, project, task_id)
    finally:
        conn.close()
    down = warn_if_down(home)
    if down is not None:
        info["daemon_down"] = down.text
    if as_json:
        import json as _json

        emit_json(info)
    else:
        print(format_explanation(info))
    return 0 if info.get("ok") else 1


def _cmd_completion(home: Path, rest: list[str]) -> int:
    """tq completion bash|zsh|pwsh — print a completion script built from the command table."""
    from tqdaemon.cli_table import build_table, completion_script

    if len(rest) != 1 or rest[0] not in ("bash", "zsh", "pwsh"):
        print("Usage: tq completion bash|zsh|pwsh", file=sys.stderr)
        return 2
    print(completion_script(rest[0], build_table(__doc__ or "", COMMANDS)), end="")
    return 0


COMMANDS: dict[str, Callable[[Path, list[str]], int]] = {
    "completion": _cmd_completion,
    "why": _cmd_why,
    "diff": _cmd_diff,
    "top": _cmd_top,
    "clone": _cmd_clone,
    "start": _cmd_start,
    "stop-daemon": _cmd_stop_daemon,
    "restart": _cmd_restart,
    "status": _cmd_status,
    "list": _cmd_list,
    "describe": _cmd_describe,
    "sync": _cmd_sync,
    "archive": _cmd_archive,
    "retry": _cmd_retry,
    "add": _cmd_add,
    "submit": _cmd_add,
    "run": _cmd_run,
    "wrap": _cmd_wrap,
    "stop": _cmd_stop,
    "suspend": _cmd_suspend,
    "approve": _cmd_approve,
    "hold": _cmd_hold,
    "unhold": _cmd_unhold,
    "pause": _cmd_pause,
    "resume": _cmd_resume,
    "freeze": _cmd_freeze,
    "unfreeze": _cmd_unfreeze,
    "steer": _cmd_steer,
    "release": _cmd_release,
    "relocate": _cmd_relocate,
    "patch": _cmd_patch,
    "claim": _cmd_claim,
    "version": _cmd_version,
    "force": _cmd_force,
    "start-now": _cmd_start_now,
    "limits": _cmd_limits,
    "reverify": _cmd_reverify,
    "locks": _cmd_locks,
    "remove": _cmd_remove,
    "priority": _cmd_priority,
    "migrate": _cmd_migrate,
    "config": _cmd_config,
    "logs": _cmd_logs,
    "detect": _cmd_detect,
    "doctor": _cmd_doctor,
    "port": _cmd_port,
    "log": _cmd_log,
    "my-tasks": _cmd_my_tasks,
    "capacity": _cmd_capacity,
    "plan": _cmd_plan,
    "report": _cmd_report,
    "hygiene": _cmd_hygiene,
    "diagnose": _cmd_diagnose,
    "hint": _cmd_hint,
    "lease": _cmd_lease,
    "project": _cmd_project,
    "drain": _cmd_drain,
    "messages": _cmd_messages,
    "gpu": _cmd_gpu,
    "explain": _cmd_explain,
    "metrics": _cmd_metrics,
    "export": _cmd_export,
    "import": _cmd_import,
    "token": _cmd_token,
    "validate": _cmd_validate,
    "mcp": _cmd_mcp,
    "init": _cmd_init,
    "projects": _cmd_projects,
    "set": _cmd_set,
    "resync": _cmd_resync,
    "bundle": _cmd_bundle,
    "worker": _cmd_worker,
    "group": _cmd_group,
    "suite": _cmd_suite,
    "deps": _cmd_deps,
    "tail": _cmd_tail,
    "result": _cmd_result,
    "tag": _cmd_tag,
    "watch": _cmd_watch,
    "fair-share": _cmd_fair_share,
    "sleep": _cmd_sleep,
    "wake": _cmd_wake,
    "wait": _cmd_wait,
    "master-status": _cmd_master_status,
    "master-migrate": _cmd_master_migrate,
    "usage": _cmd_usage,
    "agents": _cmd_agents,
    "health": _cmd_health,
    "prune": _cmd_prune,
}


_KNOWN_FLAGS: set[str] | None = None


def _known_flags() -> set[str]:
    """Every long option the CLI understands: flags in the help text plus flag literals in the package."""
    global _KNOWN_FLAGS
    if _KNOWN_FLAGS is None:
        import re

        flags = set(re.findall(r"(--[a-z0-9][a-z0-9-]*)", __doc__ or ""))
        for p in Path(__file__).parent.glob("*.py"):
            try:
                flags.update(re.findall(r"[\"'](--[a-z0-9][a-z0-9-]*)", p.read_text(encoding="utf-8")))
            except OSError:
                pass
        _KNOWN_FLAGS = flags
    return _KNOWN_FLAGS


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    home = _home()

    # I-01: Force UTF-8 stdout on Windows to avoid cp1252 crashes on box-drawing chars
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        import io

        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

    if not args or args[0] in ("--help", "-h", "help"):
        print(__doc__)
        return 0

    if args[0] in ("--version", "-V", "version"):
        return _cmd_version(home, args[1:])

    cmd, *rest = args

    # Record command usage (fire-and-forget; never raises)
    def _record_usage(command: str, flags: list[str]) -> None:
        import json
        import time

        try:
            path = home / "usage.jsonl"
            entry = {"ts": round(time.time()), "cmd": command, "flags": [f for f in flags if f.startswith("-")]}
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
        except OSError:
            pass

    if cmd not in (
        "usage",
        "agents",
        "health",
        "status",
        "list",
        "watch",
        "doctor",
        "port",
        "workers",
        "logs",
        "log",
        "tail",
        "result",
    ):
        _record_usage(cmd, rest)

    handler = COMMANDS.get(cmd)
    if handler is None:
        print(f"Unknown command: {cmd}\n{__doc__}", file=sys.stderr)
        return 2
    opts = rest[: rest.index("--")] if "--" in rest else rest
    if "--help" in opts or "-h" in opts:
        # Never run the command for a help request; show its usage lines.
        from tqdaemon.cli_table import build_table

        lines = build_table(__doc__ or "", COMMANDS)[cmd].usage
        print("\n".join(lines) if lines else __doc__)
        return 0
    unknown = [a for a in opts if a.startswith("--") and a.split("=", 1)[0] not in _known_flags()]
    if unknown:
        print(f"Unknown option(s) for tq {cmd}: {' '.join(unknown)}   (see: tq {cmd} --help)", file=sys.stderr)
        return 2
    import time as _t

    _t0 = _t.monotonic()
    rc = handler(home, rest)
    _record_cli_call(home, cmd, rest, _t0, rc)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
