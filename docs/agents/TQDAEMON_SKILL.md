# Skill: tqdaemon (local job queue)

Use this when the user (or you) needs to run work that lasts more than ~30 seconds on a workstation: builds, test suites, ML training, overnight sweeps. Prefer **tqdaemon** over blocking shell commands.

## When to offload

- Commands that would block the chat for >~30s, or need RAM/GPU that other jobs also use.
- Multi-step DAGs (`depends_on`), cron/scheduled jobs, or cooperative checkpoint/resume.
- Sharing one GPU with Ollama / other CUDA processes.

Do **not** invent YAML fields, CLI commands, or worker APIs. Field reference: `docs/task_standards.md`. CLI: README / `docs/operators/cli.md`. MCP: `docs/mcp.md`.

## Wire MCP

Cursor (`~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "tqdaemon": {
      "command": "tq",
      "args": ["mcp"],
      "env": {
        "TQDAEMON_HOME": "C:\\Users\\YOU\\.tqdaemon",
        "TQ_OPERATOR": "YOU"
      }
    }
  }
}
```

Claude Code: `claude mcp add tqdaemon --scope user -e TQDAEMON_HOME="$HOME/.tqdaemon" -e TQ_OPERATOR=YOU -- tq mcp`

Set `TQ_OPERATOR` so `started_by` / `queue_overview(section="mine")` work.

## Agent workflow

1. `list_projects` — discover registered roots (or ask the user to register via `projects.yaml`).
2. Create work with `submit_task` (preferred; `matrix` for variants) or write YAML under `<project>/experiments/operator_queue/` then `maintain(action="sync")` / `tq sync`.
3. One-off without hand-written YAML: `tq run --project P [--ram N] [--vram N] [--cpu N] -- <cmd…>`.
4. Wait with `wait_for_task` (short `timeout_sec`, repeat on `timed_out`) then `task_result`. Or `drain_events` / `tq wait`.
5. If stuck: `inspect_task` (`section` why / summary, or `error_code`), or `tq why` / `tq explain project/task`.

`retry_task` only re-queues **existing** terminal tasks — they do not create.

## Progress & suspend in task scripts

Use [`clients/python/tq_client.py`](../../clients/python/tq_client.py) (or C++ client): progress `(N%)`, metrics, cooperative suspend/hold (`exit 75`), checkpoint cadence. Cookbook: [`task-script-cookbook.md`](task-script-cookbook.md).

## Hard rules

- Long jobs → queue YAML / `tq run` / MCP submit — not in-session background shells.
- Do not `tq unfreeze` / `tq unhold` unless the owner asked.
- `enabled: true` does not re-queue completed/failed tasks — use `tq retry` / `retry_task`.
- `dispatch: remote` prefers online workers, else local — not a way to park work with no remotes.
