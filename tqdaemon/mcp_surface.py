"""The public MCP tool list: 17 task-shaped tools over the original 35 handlers.

Each public tool routes a call to one original handler (``route``), chosen by a selector argument
(``section``, ``kind``, ``action``) or by which arguments are present. The original names stay callable for
clients that know them; ``tools/list`` shows them only with ``TQ_MCP_LEGACY_TOOLS=1``, and their results carry a
``deprecated`` hint naming the replacement. Planned removal: not before 0.17.
"""

from __future__ import annotations

import copy
from typing import Any

# name -> (title, read_only, destructive, idempotent, description, source tools whose parameters it takes,
#          extra properties, required)
_Spec = tuple[str, bool, bool, bool, str, tuple[str, ...], dict[str, Any], list[str]]

_INSPECT_SECTIONS = {
    "summary": "diagnose",
    "why": "why_not_running",
    "progress": "progress_snapshot",
    "hint": "hint_show",
}
_OVERVIEW_SECTIONS = {
    "status": "queue_status",
    "capacity": "capacity",
    "health": "task_health",
    "attention": "attention_list",
    "plan": "queue_plan",
    "mine": "my_tasks",
}
_DRAIN_KINDS = {"tasks": "drain_notifications", "messages": "drain_messages"}
_MAINTAIN_ACTIONS = {"archive": "archive_tasks", "hint_reset": "hint_reset", "sync": "sync_project"}


def _enum(values: list[str], desc: str) -> dict[str, Any]:
    return {"type": "string", "enum": values, "description": desc}


_SPECS: dict[str, _Spec] = {
    "submit_task": (
        "Submit a task",
        False,
        False,
        False,
        "Add a new task from YAML text; it starts when its resources fit. Pass matrix to expand one YAML into a "
        "task per variant. Use validate first to check the YAML, wait_for_task to block until it ends. "
        "Writes a YAML into the project's queue folder. Returns the task id(s) and a next-step hint.",
        ("submit_task", "submit_matrix"),
        {},
        ["project", "yaml_text"],
    ),
    "retry_task": (
        "Retry tasks",
        False,
        False,
        False,
        "Run a finished task again (give task_id), or many at once (give tasks, group, suite, status or "
        "downstream_of instead; dry_run=true previews). Use submit_task for a new task. Returns the action taken "
        "for each selected task.",
        ("retry_task", "retry_tasks"),
        {},
        [],
    ),
    "stop_task": (
        "Stop or cancel a task",
        False,
        True,
        True,
        "End a running or queued task: the process is asked to stop and checkpoint (hard=true kills it). "
        "Use hold_task to pause it while keeping its memory. Returns {ok, message}.",
        ("stop_task",),
        {},
        ["project", "task_id"],
    ),
    "hold_task": (
        "Pause or resume a task",
        False,
        False,
        True,
        "Pause a running task in place, keeping its memory (action=hold, default), or resume it (action=unhold). "
        "Use stop_task to end it. Returns {ok, message}; fails if the task is not running.",
        ("hold_task", "unhold_task"),
        {"action": _enum(["hold", "unhold"], "hold (default) pauses the task; unhold resumes it")},
        ["project", "task_id"],
    ),
    "approve_task": (
        "Approve a gated task",
        False,
        False,
        False,
        "Allow one start of a task that waits with tq.block.approval (requires_approval: true). The approval is "
        "audited. Returns {ok, message} or {ok: false, error}.",
        ("approve_task",),
        {},
        ["project", "task_id"],
    ),
    "patch_task": (
        "Change task fields",
        False,
        False,
        True,
        "Change priority, enabled, wall-clock cap or attempts of an existing task; edits its YAML file. "
        "Returns {ok, updated}.",
        ("patch_task",),
        {},
        ["project", "task_id", "updates"],
    ),
    "wait_for_task": (
        "Wait for tasks to finish",
        True,
        False,
        True,
        "Block until chosen tasks settle (or the first, with mode=any), streaming progress. Use drain_events to "
        "follow every task end instead. Returns each task's final status and result, or timed_out.",
        ("wait_for_task",),
        {},
        [],
    ),
    "task_result": (
        "Task result",
        True,
        False,
        True,
        "The outcome of one task: status, exit code, metrics, artifacts and stop details. Use inspect_task to "
        "find out why it failed.",
        ("task_result",),
        {},
        ["project", "task_id"],
    ),
    "log_tail": (
        "Read a task log",
        True,
        False,
        True,
        "Read or page through a task's output (offset, max_bytes, grep). Use inspect_task for a summary with the "
        "error lines extracted. Returns text and the next offset.",
        ("log_tail",),
        {},
        ["project", "task_id"],
    ),
    "list_projects": (
        "List projects",
        True,
        False,
        True,
        "The registered projects: valid names for the project argument of every other tool. "
        "Returns {projects: [{name, queue_dir, root, set}], count}.",
        ("list_projects",),
        {},
        [],
    ),
    "clone_task": (
        "Clone a task",
        False,
        False,
        False,
        "Copy an existing task to a new task_id with optional overrides (priority, resources, args). "
        "Same as `tq clone --set`. Writes the YAML and syncs. Use submit_task for a brand-new task.",
        ("clone_task",),
        {},
        ["project", "task_id", "new_task_id"],
    ),
    "inspect_task": (
        "Inspect a task",
        True,
        False,
        True,
        "Look into one task. section=summary (default): runs, log tail, error excerpt, worker and resources; "
        "why: why it is not running (block reason, dry-run verdict); progress: live progress and resource use "
        "(task_id optional: all running tasks of the project); hint: where its RAM reservation comes from. "
        "Give error_code alone to explain any tq.* code. Use task_result for just the outcome.",
        ("diagnose", "why_not_running", "progress_snapshot", "hint_show", "explain_error"),
        {"section": _enum(list(_INSPECT_SECTIONS), "What to look at (default summary)")},
        [],
    ),
    "queue_overview": (
        "Queue overview",
        True,
        False,
        True,
        "The whole queue. section=status (default): daemon up, port, task counts, recent events; capacity: free "
        "CPU, RAM and GPU per node; health: status counts and broken dependencies of a project; attention: tasks "
        "needing a person or agent; plan: what would start next and why (starts nothing); mine: your own tasks.",
        ("queue_status", "capacity", "task_health", "attention_list", "queue_plan", "my_tasks"),
        {"section": _enum(list(_OVERVIEW_SECTIONS), "What to show (default status)")},
        [],
    ),
    "report": (
        "Reports",
        True,
        False,
        True,
        "Trends over days. kind=summary (default): run counts and error codes; hygiene: archive proposals for "
        "old tasks; usage: which tools, agents and clients use the queue.",
        ("report", "agent_usage_summary"),
        {"kind": _enum(["summary", "hygiene", "usage"], "Which report (default summary)")},
        [],
    ),
    "drain_events": (
        "Read new events",
        True,
        False,
        True,
        "Read what happened since your cursor. kind=tasks (default): task ends (pass the returned cursor as "
        "since next time); messages: advice and problem reports for a project (pass last_id as since_id). "
        "wait_sec long-polls. Use ack_message to close a message, wait_for_task to block on chosen tasks.",
        ("drain_notifications", "drain_messages"),
        {"kind": _enum(list(_DRAIN_KINDS), "tasks (default) or messages")},
        [],
    ),
    "ack_message": (
        "Acknowledge a message",
        False,
        False,
        True,
        "Mark a message from drain_events(kind=messages) as read, so it is not returned again. Returns {ok, id}.",
        ("ack_message",),
        {},
        ["id"],
    ),
    "maintain": (
        "Queue upkeep",
        False,
        True,
        True,
        "Upkeep actions. action=archive: move finished tasks out of the queue (dry_run=true previews; else moves "
        "YAML files and deletes their rows); hint_reset: delete a task's learned RAM peaks after an unusual run; "
        "sync: re-read a project's YAML files now (needs a running daemon).",
        ("archive_tasks", "hint_reset", "sync_project"),
        {"action": _enum(list(_MAINTAIN_ACTIONS), "Which upkeep action")},
        ["action", "project"],
    ),
    "validate": (
        "Validate task YAML",
        True,
        False,
        True,
        "Check task YAML without queueing anything: give yaml_text to check text before submit_task, or only "
        "project to lint the files already in its queue folder (deep=true also checks commands, deps and fit). "
        "Returns {ok, valid, ...errors and warnings}.",
        ("validate_task_yaml", "validate_queue"),
        {},
        [],
    ),
}

PUBLIC_NAMES = tuple(_SPECS)

# Original name -> how to call it now (shown in the deprecated hint).
LEGACY_HINTS: dict[str, str] = {
    "submit_matrix": "submit_task(matrix=...)",
    "enqueue_task": "retry_task",
    "retry_tasks": "retry_task(tasks=...)",
    "unhold_task": "hold_task(action='unhold')",
    "diagnose": "inspect_task",
    "why_not_running": "inspect_task(section='why')",
    "progress_snapshot": "inspect_task(section='progress')",
    "hint_show": "inspect_task(section='hint')",
    "explain_error": "inspect_task(error_code=...)",
    "queue_status": "queue_overview",
    "capacity": "queue_overview(section='capacity')",
    "task_health": "queue_overview(section='health')",
    "attention_list": "queue_overview(section='attention')",
    "queue_plan": "queue_overview(section='plan')",
    "my_tasks": "queue_overview(section='mine')",
    "agent_usage_summary": "report(kind='usage')",
    "drain_notifications": "drain_events",
    "drain_messages": "drain_events(kind='messages')",
    "archive_tasks": "maintain(action='archive')",
    "hint_reset": "maintain(action='hint_reset')",
    "sync_project": "maintain(action='sync')",
    "validate_task_yaml": "validate(yaml_text=...)",
    "validate_queue": "validate(project=...)",
}


def _pick(table: dict[str, str], value: Any, default: str, what: str) -> str:
    key = default if value in (None, "") else str(value)
    if key not in table:
        raise ValueError(f"unknown {what} {key!r}; use one of: {', '.join(table)}")
    return table[key]


def route(name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Map a public tool call to (original tool name, its arguments)."""
    a = dict(args)
    if name == "submit_task":
        return ("submit_matrix" if a.get("matrix") else "submit_task"), a
    if name == "retry_task":
        return ("retry_task" if a.get("task_id") else "retry_tasks"), a
    if name == "hold_task":
        action = a.pop("action", None) or "hold"
        return _pick({"hold": "hold_task", "unhold": "unhold_task"}, action, "hold", "action"), a
    if name == "inspect_task":
        section = a.pop("section", None)
        if a.get("error_code") and not a.get("task_id") and section in (None, ""):
            return "explain_error", {"error_code": a["error_code"]}
        return _pick(_INSPECT_SECTIONS, section, "summary", "section"), a
    if name == "queue_overview":
        return _pick(_OVERVIEW_SECTIONS, a.pop("section", None), "status", "section"), a
    if name == "report":
        if a.get("kind") == "usage":
            a.pop("kind")
            return "agent_usage_summary", a
        return "report", a
    if name == "drain_events":
        return _pick(_DRAIN_KINDS, a.pop("kind", None), "tasks", "kind"), a
    if name == "maintain":
        return _pick(_MAINTAIN_ACTIONS, a.pop("action", None), "", "action"), a
    if name == "validate":
        return ("validate_task_yaml" if a.get("yaml_text") else "validate_queue"), a
    return name, a


def build_public(legacy_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The 17 public tool specs; parameters are copied from the original tools they route to."""
    by_name = {t["name"]: t for t in legacy_tools}
    out: list[dict[str, Any]] = []
    for name, (title, read_only, destructive, idempotent, desc, sources, extra, required) in _SPECS.items():
        props: dict[str, Any] = {}
        for src in sources:
            for pname, prop in ((by_name[src].get("inputSchema") or {}).get("properties") or {}).items():
                props.setdefault(pname, copy.deepcopy(prop))
        props.update(copy.deepcopy(extra))  # a selector replaces a same-named source parameter (report.kind)
        schema: dict[str, Any] = {"type": "object", "properties": props}
        if required:
            schema["required"] = list(required)
        out.append(
            {
                "name": name,
                "title": title,
                "description": desc,
                "inputSchema": schema,
                "annotations": {
                    "title": title,
                    "readOnlyHint": read_only,
                    "destructiveHint": destructive,
                    "idempotentHint": idempotent,
                    "openWorldHint": False,
                },
            }
        )
    return out
