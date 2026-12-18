"""Listing metadata for the MCP tools: titles, annotations, usage guidance, shared parameter wording.

Kept apart from the schemas in ``mcp_server.TOOLS`` so each tool's description says what it does, when to use it
(and which sibling to use instead), and what it changes. ``finish_tools`` merges it in once at import.
"""

from __future__ import annotations

import re
from typing import Any

# (title, read_only, destructive, idempotent). Every tool talks only to the local queue: openWorldHint is false.
_HINTS: dict[str, tuple[str, bool, bool, bool]] = {
    "my_tasks": ("My tasks", True, False, True),
    "capacity": ("Host capacity", True, False, True),
    "attention_list": ("Tasks needing attention", True, False, True),
    "task_health": ("Queue health report", True, False, True),
    "why_not_running": ("Why is a task not running", True, False, True),
    "queue_plan": ("Scheduler dry run", True, False, True),
    "archive_tasks": ("Archive finished tasks", False, True, True),
    "diagnose": ("Diagnose one task", True, False, True),
    "explain_error": ("Explain an error code", True, False, True),
    "report": ("Runs and hygiene report", True, False, True),
    "queue_status": ("Daemon status", True, False, True),
    "drain_notifications": ("Read task-end events", True, False, True),
    "drain_messages": ("Read project messages", True, False, True),
    "ack_message": ("Acknowledge a message", False, False, True),
    "log_tail": ("Read a task log", True, False, True),
    "enqueue_task": ("Re-queue a task", False, False, False),
    "patch_task": ("Change task fields", False, False, True),
    "retry_task": ("Retry a task", False, False, False),
    "retry_tasks": ("Retry a batch of tasks", False, False, False),
    "stop_task": ("Stop or cancel a task", False, True, True),
    "hold_task": ("Pause a running task in place", False, False, True),
    "approve_task": ("Approve a gated task", False, False, False),
    "unhold_task": ("Resume a held task", False, False, True),
    "submit_task": ("Submit a task", False, False, False),
    "submit_matrix": ("Submit a task matrix", False, False, False),
    "list_projects": ("List projects", True, False, True),
    "clone_task": ("Clone a task", False, False, False),
    "wait_for_task": ("Wait for tasks to finish", True, False, True),
    "agent_usage_summary": ("Usage analytics", True, False, True),
    "task_result": ("Task result", True, False, True),
    "progress_snapshot": ("Live progress and resources", True, False, True),
    "hint_show": ("Explain a RAM hint", True, False, True),
    "hint_reset": ("Reset learned RAM hints", False, True, True),
    "sync_project": ("Sync a project's YAMLs", False, False, True),
    "validate_task_yaml": ("Validate task YAML", True, False, True),
    "validate_queue": ("Lint the queue folders", True, False, True),
}

# Appended to each description: when to use the tool, which sibling to use instead, side effects, return shape.
_GUIDANCE: dict[str, str] = {
    "my_tasks": "Use this to see your own tasks; use attention_list for problems only, or task_health for counts. "
    "Returns a list of tasks with status and progress.",
    "capacity": "Use this before submitting large jobs to see what fits now; use queue_plan to see what starts next. "
    "Returns free and reserved CPU, RAM and GPU per node.",
    "attention_list": "Use this to find tasks that need a human or agent; use diagnose on one of them for detail. "
    "Returns a list of tasks with status, error code and last error.",
    "task_health": "Use this for a whole-project overview; use attention_list when you only want the problems. "
    "Returns status counts, broken dependencies, attention items and disabled tasks.",
    "why_not_running": "Use this when one task stays queued; use queue_plan to see the whole next tick. "
    "Returns the block reason, its error code and a dry-run verdict.",
    "queue_plan": "Use this to preview admission order without starting anything; use why_not_running for one task. "
    "Returns entries with position, verdict, reason and score.",
    "archive_tasks": "Use this to clear finished tasks out of the queue; use report kind=hygiene to find candidates. "
    "Moves YAML files and deletes database rows when dry_run=false.",
    "diagnose": "Use this to investigate one failed or stuck task; use task_result for just the outcome. "
    "Returns runs, log tail, error excerpt, worker and resource details.",
    "explain_error": "Use this to read what an error code such as tq.block.ram means and what to do about it. "
    "Works without a daemon. Returns {ok, code, known, description, block_kind}.",
    "report": "Use this for trends over days; use task_health for the current state. "
    "Returns aggregate counts (summary) or archive proposals (hygiene).",
    "queue_status": "Use this to check the daemon is up and what it is doing; use capacity for free resources. "
    "Returns home, port, task counts and recent daemon events.",
    "drain_notifications": "Use this to follow task ends across many tasks; use wait_for_task to block on chosen tasks. "
    "Returns events and the cursor to pass as since next time.",
    "drain_messages": "Use this to read advice and problem reports for a project; ack_message closes one. "
    "Returns messages and last_id to pass as since_id next time.",
    "ack_message": "Use this after acting on a message from drain_messages. Marks it read; it is not returned again. "
    "Returns {ok, id}.",
    "log_tail": "Use this to read or stream a task's output; use diagnose for a summary with errors extracted.",
    "enqueue_task": "Use this to run a finished task again; use retry_tasks for many tasks or submit_task for a new one.",
    "patch_task": "Use this to change priority, enabled, caps or attempts of an existing task; edits its YAML file.",
    "retry_task": "Same as enqueue_task; use retry_tasks for a batch.",
    "retry_tasks": "Use this for many tasks at once; use retry_task for one. Re-queues every selected task unless "
    "dry_run=true. Returns the selected tasks and the action taken for each.",
    "stop_task": "Use this to end a task; use hold_task to pause it while keeping its memory. "
    "The running process is asked to stop (or killed with hard=true).",
    "hold_task": "Use this to pause a running task briefly without losing its state; unhold_task resumes it, "
    "stop_task ends it. Returns {ok, duration_sec, message}; fails if the task is not running.",
    "approve_task": "Use this when a task waits with tq.block.approval. Allows one start; the approval is audited. "
    "Returns {ok, message} or {ok: false, error}.",
    "unhold_task": "Use this to resume a task paused with hold_task. Returns {ok, message}.",
    "submit_task": "Use this to add a new task; use validate_task_yaml first to check it, or submit_matrix for "
    "variants. Writes a YAML into the project's queue folder.",
    "submit_matrix": "Use this for many variants of one task; use submit_task for a single task. "
    "Writes one YAML that expands into a task per variant.",
    "list_projects": "Use this to find valid project names for other tools. Returns {projects: [{name, queue_dir, root, set}], count}.",
    "clone_task": "Use this to copy an existing task to a new id with overrides; use submit_task for a brand-new YAML. "
    "Writes the clone and syncs. Returns {ok, project, task_id, path}.",
    "wait_for_task": "Use this to block until chosen tasks finish; use drain_notifications to follow all task ends.",
    "agent_usage_summary": "Use this to see how tools and agents use the queue; use report for run outcomes.",
    "task_result": "Use this for the outcome of one task; use diagnose when you need to find out why it failed. "
    "Returns status, exit code, metrics, artifacts and stop details.",
    "progress_snapshot": "Use this for live progress of running tasks; use task_result once a task has finished.",
    "hint_show": "Use this when a task's RAM reservation looks wrong; hint_reset clears bad history. "
    "Returns {ok, ram_gib, source, declared_ram_gib, own_peaks_gib, dropped_outlier, ...}.",
    "hint_reset": "Use this after a run with an unusual memory peak skewed the hint; hint_show explains the hint first. "
    "Deletes learned peaks from run history. Returns {ok}.",
    "sync_project": "Use this after editing YAML files by hand so the queue picks them up now. "
    "Needs a running daemon. Returns the daemon's sync result, or {ok: false, error} when it is unreachable.",
    "validate_task_yaml": "Use this before submit_task; use validate_queue for files already in the queue. "
    "Writes nothing to the queue. Returns {ok, valid, task_ids, count} or {ok: false, valid: false, error}.",
    "validate_queue": "Use this to check YAMLs already on disk; use validate_task_yaml for text you have not "
    "submitted. Returns {ok, valid, error_count, warning_count, errors, warnings, truncated}.",
}

# Wording shared by every tool that takes these parameters (only filled where the schema has none).
_SHARED_PARAMS: dict[str, str] = {
    "project": "Registered project name (see list_projects)",
    "task_id": "Task id within the project (the YAML file name without .yaml)",
    "operator": "Operator name to match against started_by (default: TQ_OPERATOR)",
    "suite": "Only tasks in this suite",
    "group": "Only tasks in this group",
    "tag": "Only tasks with this tag",
    "status": "Task status or list of statuses, e.g. failed",
    "since": "ISO timestamp; only items after it",
    "wait_sec": "Long-poll up to this many seconds (max 100) if nothing new",
    "reason": "Free-text reason, stored with the action",
    "duration_sec": "How long to hold, in seconds (default 600)",
    "days": "Window in days (default 7)",
    "id": "Message id from drain_messages",
    "run_id": "Run id (from diagnose or task_result); clears only that run's peak",
    "channel": "Only calls from this channel (mcp, cli, ui)",
    "limit": "Maximum rows returned",
    "filename": "Optional file name for the YAML (default: generated)",
    "yaml_text": "Task YAML text",
    "mode": "all (default): return when every selected task has settled; any: return at the first",
}

_LEGACY_PREFIX = re.compile(r"^(?:W\d+\.\d+(?:/F\d+)?|C\d|M\d|Wave [A-Z]):\s*")


def finish_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add title, annotations, guidance and shared parameter descriptions to *tools* (in place)."""
    for tool in tools:
        name = tool["name"]
        title, read_only, destructive, idempotent = _HINTS[name]
        desc = _LEGACY_PREFIX.sub("", str(tool.get("description") or "")).strip()
        extra = _GUIDANCE.get(name, "")
        tool["description"] = f"{desc} {extra}".strip() if extra else desc
        tool["title"] = title
        tool["annotations"] = {
            "title": title,
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": idempotent,
            "openWorldHint": False,
        }
        for pname, prop in ((tool.get("inputSchema") or {}).get("properties") or {}).items():
            if not prop.get("description") and pname in _SHARED_PARAMS:
                prop["description"] = _SHARED_PARAMS[pname]
    return tools
