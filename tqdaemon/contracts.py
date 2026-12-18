"""Single-source operation contracts (C-051).

Field lists here drive MCP ``inputSchema`` generation (and can grow into OpenAPI /
CLI validation). Handlers stay free-form; contracts define the public shape.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Field:
    name: str
    typ: str  # JSON Schema type: string|integer|number|boolean|object|array
    description: str = ""
    required: bool = False
    enum: tuple[str, ...] | None = None
    items: str | None = None  # array item type


@dataclass(frozen=True)
class OpContract:
    """One agent/operator-facing operation shared across MCP (and later CLI/OpenAPI)."""

    name: str
    description: str
    fields: tuple[Field, ...]
    cli: str | None = None
    http_method: str | None = None
    http_path: str | None = None

    def mcp_input_schema(self) -> dict[str, Any]:
        props: dict[str, Any] = {}
        required: list[str] = []
        for f in self.fields:
            spec: dict[str, Any] = {"type": f.typ}
            if f.description:
                spec["description"] = f.description
            if f.enum:
                spec["enum"] = list(f.enum)
            if f.typ == "array" and f.items:
                spec["items"] = {"type": f.items}
            props[f.name] = spec
            if f.required:
                required.append(f.name)
        out: dict[str, Any] = {"type": "object", "properties": props}
        if required:
            out["required"] = required
        return out

    def mcp_tool(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.mcp_input_schema(),
        }

    def validate_args(self, args: dict[str, Any] | None) -> list[str]:
        """Return human-readable errors for missing required keys (types are soft)."""
        args = args or {}
        errs: list[str] = []
        for f in self.fields:
            if f.required and f.name not in args:
                errs.append(f"missing required field: {f.name}")
            elif f.name in args and f.enum is not None and args[f.name] not in f.enum:
                errs.append(f"{f.name} must be one of {list(f.enum)}")
        return errs


# Core agent surface — expand over time; mcp_server overlays these schemas onto TOOLS.
CONTRACTS: dict[str, OpContract] = {
    "why_not_running": OpContract(
        name="why_not_running",
        description=(
            "Why a task is (not) running: the scheduler's last block reason, unmet dependency, "
            "paused project, max_attempts, plus a dry-run verdict for queued tasks. Same as `tq why`."
        ),
        fields=(
            Field("project", "string", required=True),
            Field("task_id", "string", required=True),
        ),
        cli="why",
        http_method="GET",
        http_path="/api/why/<project>/<task_id>",
    ),
    "task_result": OpContract(
        name="task_result",
        description=(
            "C4: Structured result for any task: status, exit_code, duration, peak resources, "
            "metrics (from TQ_METRIC lines), artifacts, error_code, block_reason, "
            "stop_reason, stopped_by, stop_summary (why it was stopped — human or TqDaemon), "
            "eta (time left, or how much was left when the run was stopped; see wait_for_task)."
        ),
        fields=(
            Field("project", "string", required=True),
            Field("task_id", "string", required=True),
        ),
        cli="result",
    ),
    "submit_task": OpContract(
        name="submit_task",
        description=(
            "C1: Submit a YAML task directly without writing a file to disk. "
            "POSTs yaml_text to the master's /api/cli/add route. "
            "Returns {ok, task_ids, errors: [{field, message}]}."
        ),
        fields=(
            Field("project", "string", "Registered project name", required=True),
            Field("yaml_text", "string", "Full YAML content of the task", required=True),
            Field("filename", "string", "Optional filename hint (default: unique submitted_*.yaml)"),
            Field(
                "client_key",
                "string",
                "Optional idempotency key (<=128 chars). Retrying with the same key and body returns the "
                "first submission's task_ids (deduplicated: true) instead of creating a duplicate.",
            ),
            Field(
                "wait",
                "boolean",
                "Also block until the task settles (see wait_for_task); result gains a 'wait' object",
            ),
            Field("timeout_sec", "number", "With wait=true: max seconds (default 60, cap 100)"),
        ),
        cli="submit",
        http_method="POST",
        http_path="/api/cli/add",
    ),
    "wait_for_task": OpContract(
        name="wait_for_task",
        description=(
            "C3: Block until task(s) settle (completed/failed/interrupted/stopped/suspended; "
            "disabled returns as settled but not finished; deleted mid-wait → status removed / "
            "tq.wait.removed, not not_found). Preferred way to learn a task finished. "
            'Select with project+task_id, tasks=["proj/id", ...], or filters project/suite/group/tag/mine '
            "(filters wait only for tasks not yet settled). mode=all (default) or any. "
            "Returns {ok, done, timed_out, waited_sec, tasks:[…], pending, not_found}. "
            "Capped at ~100 s per call (below MCP client timeouts): if timed_out is true, call again. "
            "Then call task_result for metrics/artifacts."
        ),
        fields=(
            Field("project", "string"),
            Field("task_id", "string"),
            Field("tasks", "array", "project/task_id keys", items="string"),
            Field("suite", "string"),
            Field("group", "string"),
            Field("tag", "string"),
            Field("mine", "boolean", "tasks started by TQ_OPERATOR"),
            Field("mode", "string", enum=("all", "any")),
            Field("include_finished", "boolean", "filters: also include already-settled tasks"),
            Field("timeout_sec", "number", "default 60, capped at 100"),
            Field("poll_sec", "number", "max poll interval (default 5)"),
        ),
        cli="wait",
    ),
    "clone_task": OpContract(
        name="clone_task",
        description=(
            "C-050: Clone an existing task YAML to a new task_id with optional field overrides "
            "(same as `tq clone --set`). Writes the file and syncs the project."
        ),
        fields=(
            Field("project", "string", required=True),
            Field("task_id", "string", "Source task_id", required=True),
            Field("new_task_id", "string", "Destination task_id", required=True),
            Field("overrides", "object", "Top-level YAML overrides (priority, resources, args, …)"),
        ),
        cli="clone",
        http_method="POST",
        http_path="/api/cli/clone",
    ),
    "queue_plan": OpContract(
        name="queue_plan",
        description=(
            "Dry run of the scheduler's next tick: queued tasks in admit order with verdict, reason and the "
            "automatic ordering breakdown (score / score_text: priority plus nearly_done, short, spread, cpu_share). "
            "Same as `tq plan --json`. `project` keeps only that project's entries (positions stay global)."
        ),
        fields=(
            Field("project", "string"),
            Field("limit", "integer", "queue entries to plan (default 20, max 200)"),
        ),
        cli="plan",
        http_method="GET",
        http_path="/api/plan",
    ),
    "retry_task": OpContract(
        name="retry_task",
        description=(
            "W6.8: Alias for enqueue_task — re-queue a terminal task "
            "(failed/interrupted/stopped/completed/suspended/unknown). "
            "Optional `set` overrides like enqueue_task. Returns {ok, status}."
        ),
        fields=(
            Field("project", "string", required=True),
            Field("task_id", "string", required=True),
            Field("set", "object", "Optional arg overrides (overridable_args keys)"),
        ),
        cli="retry",
    ),
    "stop_task": OpContract(
        name="stop_task",
        description=(
            "W6.8: Request cooperative stop of a running task, or cancel a queued one (it becomes interrupted). "
            "Optional reason is stored on the latest run (same as tq stop --reason) for owners/diagnose. "
            "Returns {ok, status, message, eta?} — eta is how much was left when the stop was requested."
        ),
        fields=(
            Field("project", "string", required=True),
            Field("task_id", "string", required=True),
            Field("reason", "string", "Why the task was stopped (stored on runs.stop_reason, max 200 chars)"),
            Field("hard", "boolean", "Hard stop: kill the process tree now, no checkpoint grace (tq stop --now)"),
        ),
        cli="stop",
    ),
    "hold_task": OpContract(
        name="hold_task",
        description=(
            "Ask a running task to idle in-process for duration_sec (control action hold). "
            "Keeps RAM/GPU; not the same as project freeze or suspend/exit 75. "
            "Task must poll TQ_CONTROL_FILE (tq_client.maybe_hold / maybe_suspend)."
        ),
        fields=(
            Field("project", "string", required=True),
            Field("task_id", "string", required=True),
            Field("duration_sec", "number", "Hold duration in seconds (default 600)"),
            Field("reason", "string"),
        ),
        cli="hold",
    ),
    "approve_task": OpContract(
        name="approve_task",
        description="Grant one start to a task with requires_approval: true (tq.block.approval). Audited.",
        fields=(
            Field("project", "string", required=True),
            Field("task_id", "string", required=True),
        ),
        cli="approve",
    ),
    "unhold_task": OpContract(
        name="unhold_task",
        description="Clear a cooperative hold so the task can resume work.",
        fields=(
            Field("project", "string", required=True),
            Field("task_id", "string", required=True),
        ),
        cli="unhold",
    ),
}


def mcp_tools() -> list[dict[str, Any]]:
    """MCP tool descriptors generated from contracts (subset of the full TOOLS list)."""
    return [c.mcp_tool() for c in CONTRACTS.values()]


def apply_contracts_to_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Overlay contract-generated name/description/inputSchema onto matching TOOLS entries."""
    by_name = {t["name"]: t for t in tools}
    for name, contract in CONTRACTS.items():
        if name in by_name:
            by_name[name] = contract.mcp_tool()
        else:
            by_name[name] = contract.mcp_tool()
    # Preserve original order; append any contract-only tools at the end.
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for t in tools:
        n = t["name"]
        out.append(by_name.get(n, t))
        seen.add(n)
    for name, contract in CONTRACTS.items():
        if name not in seen:
            out.append(contract.mcp_tool())
    return out


def openapi_paths() -> dict[str, Any]:
    """Minimal OpenAPI path fragments for contracted HTTP surfaces."""
    paths: dict[str, Any] = {}
    for c in CONTRACTS.values():
        if not c.http_path or not c.http_method:
            continue
        method = c.http_method.lower()
        paths.setdefault(c.http_path, {})[method] = {
            "operationId": c.name,
            "summary": c.description.split(".")[0][:120],
            "x-tq-contract": c.name,
        }
    return paths
