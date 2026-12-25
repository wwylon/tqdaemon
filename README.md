# tqdaemon

<!-- mcp-name: io.github.wwylon/tqdaemon -->

[English](README.md) | [Polski](README.pl.md) | [中文](README.zh.md) | [العربية](README.ar.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/wwylon/tqdaemon/actions/workflows/ci.yml/badge.svg)](https://github.com/wwylon/tqdaemon/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/tqdaemon)](https://pypi.org/project/tqdaemon/)
[![Latest tag](https://img.shields.io/github/v/tag/wwylon/tqdaemon?label=version)](https://github.com/wwylon/tqdaemon/tags)
[![tqdaemon MCP server](https://glama.ai/mcp/servers/wwylon/tqdaemon/badges/score.svg)](https://glama.ai/mcp/servers/wwylon/tqdaemon)

![tqdaemon — local jobs, agents, workers](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/demo.gif)

**tqdaemon** runs heavy jobs and AI agents on your workstation — without OOM crashes
or GPU collisions. Describe each job in YAML (or `tq run`). A local **daemon** starts
work only when there is enough CPU, RAM, and GPU memory. Watch progress in a **web UI**,
the **`tq`** CLI, or from an **AI coding agent** (MCP).

Site: [tqdaemon.dev](https://tqdaemon.dev/). How it compares with cron, Celery, Slurm,
Ray and others: [docs/comparison.md](docs/comparison.md).

## First job in a minute

```bash
uv tool install tqdaemon          # or: pipx install tqdaemon
cd path/to/your/project
tq init                           # registers this folder as a project
tq start                          # starts the daemon; web UI: http://127.0.0.1:8765
tq run --ram 8 --vram 4 -- python train.py
tq why <project>/<task>           # says what a waiting job is waiting for
```

From a coding agent (Claude Code): `claude mcp add tqdaemon --scope user -- tq mcp`, then ask it to queue long
builds and tests with `submit_task` and `wait_for_task`. Details: [MCP setup](#best-start-ask-your-agent).

## Why use it

- **VRAM & RAM guardrails** — live memory + historical peaks, settle windows for CUDA
  weight-loading, optional Ollama unload before training
- **Built for coding agents (MCP)** — submit, wait, structured `tq.*` diagnostics
- **Workstation-native** — SQLite home, web dashboard, Windows & Linux process trees,
  sleep prevention, cooperative checkpointing (`exit 75`)
- **Local-first** — no cloud SaaS account, no phone-home

## What it can do

<!-- features:start -->

| Feature | What it does |
|---|---|
| [Starts a job only when it fits](docs/features.md#starts-a-job-only-when-it-fits) | Admits work on declared and measured CPU, RAM and GPU memory, so jobs wait instead of crashing the machine. |
| [GPU temperature limit](docs/features.md#gpu-temperature-limit-since-0130) | New GPU jobs wait while a GPU is at or above your limit and start again when it is 3 degrees cooler. |
| [Night-only jobs](docs/features.md#night-only-jobs-since-0130) | A job with a run window starts only inside those local-time hours and waits otherwise. |
| [Says why a job is waiting](docs/features.md#says-why-a-job-is-waiting-since-0112) | `tq why` and `tq explain` name the exact blocker (RAM, VRAM, lock, dependency, window) in one line. |
| [Automatic queue ordering](docs/features.md#automatic-queue-ordering-since-0120) | On top of project priorities, nearly-done and short jobs go first, busy projects get fewer slots and CPU is shared fairly. Weights are in Settings. |
| [Urgent jobs can pause long ones](docs/features.md#urgent-jobs-can-pause-long-ones-since-0170) | A long job that opts in with preemptible: true is asked to save and exit when a job 10+ priority points higher waits for its room, then resumes from its checkpoint. Off until preempt_enabled=1; until then the daemon only logs what it would pause. |
| [Checkpoint and restart](docs/features.md#checkpoint-and-restart) | Jobs that save checkpoints are stopped cleanly and resumed later instead of starting over. |
| [Built for coding agents](docs/features.md#built-for-coding-agents) | An MCP server lets Claude or Cursor submit a job and wait for it, with a structured reason when it cannot start. |
| [Alerts to Telegram, Slack and Discord](docs/features.md#alerts-to-telegram-slack-and-discord-since-0130) | Webhook channels with ready formats for Slack, Discord, Telegram and ntfy, plus signed generic JSON. |
| [Web dashboard](docs/features.md#web-dashboard) | Live queue, resources, logs, timeline and settings in the browser, with no build step and no cloud. |
| [Per-operator quotas](docs/features.md#per-operator-quotas-since-0180) | Cap how many jobs one agent or person can run at once, and how much GPU or wall time they use in a day. |
| [Clone a task and tweak it](docs/features.md#clone-a-task-and-tweak-it-since-0180) | Copy a task from the drawer or CLI, override RAM, VRAM or priority, and queue the copy. |
| [Browse and restore checkpoints](docs/features.md#browse-and-restore-checkpoints-since-0180) | List checkpoint files for a project in the task drawer and restore one over another path. |
| [A queue page sorted by what needs you](docs/features.md#a-queue-page-sorted-by-what-needs-you-since-0190) | Running, waiting, interrupted, failed and finished tasks in their own foldable sections, with the reason for waiting and a button that fixes it. |
| [Put one project first](docs/features.md#put-one-project-first-since-0200) | Boost, slow down or hold a whole project for a while, see beforehand when each queue would be done, and never stop a running task. |
| [Usage and forecast per project](docs/features.md#usage-and-forecast-per-project-since-0200) | CPU, GPU and running time per project over any period, compared with the time before, plus what the queue will need next. |
| [Every metric value of a run in one chart](docs/features.md#every-metric-value-of-a-run-in-one-chart-since-0200) | Click a curve to see all values a run printed, compare earlier runs, zoom, smooth and follow it live. |

**New in 0.20.0:** Put one project first; Usage and forecast per project; Every metric value of a run in one chart; What the computer itself was doing. Everything it can do: [docs/features.md](docs/features.md).

<!-- features:end -->

## Architecture

```text
  CLI / MCP / Web UI
         │
         ▼
  Daemon + SQLite  ──►  admission (CPU / RAM / VRAM)
         │                    │
         ▼                    ▼
  process tree          optional LAN workers
  (Job Object / pgid)    (lease + bundle sync)
```

## Best start: ask your agent

Tell your coding agent (Cursor, Claude Code, …) to use **tqdaemon** for long jobs:
wire MCP (`tq mcp`), submit YAML tasks (or `tq run`), and `wait_for_task` instead of
blocking the chat. Drop-in skill: **[docs/agents/TQDAEMON_SKILL.md](docs/agents/TQDAEMON_SKILL.md)**.
Setup: **[docs/mcp.md](docs/mcp.md)**.

### Cursor MCP (`~/.cursor/mcp.json`)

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

### Claude Code

```bash
claude mcp add tqdaemon --scope user \
  -e TQDAEMON_HOME="$HOME/.tqdaemon" -e TQ_OPERATOR=YOU -- tq mcp
```

## Install

**Need:** Python **3.12+**, [Git](https://git-scm.com/), [`uv`](https://docs.astral.sh/uv/).

**Platforms:** developed and tested on Windows 11; also verified on Linux (Ubuntu 24.04, daemon + task run, with and without an NVIDIA GPU path). On macOS the dependencies resolve (all wheels, including `nvidia-ml-py`, which is pure Python and only needs an NVIDIA driver when you actually have a GPU), but the daemon has not been run there yet; reports welcome.

**From PyPI:**

```bash
uv tool install tqdaemon    # preferred
pipx install tqdaemon
pip install tqdaemon
```

Or try once: `uvx --from tqdaemon tq doctor`. From source:

```powershell
git clone https://github.com/wwylon/tqdaemon.git
cd tqdaemon
uv sync
uv run tq doctor
uv run tq start
```

Open **http://127.0.0.1:8765**. Try the sample in
[`examples/minimal`](examples/minimal/) (register it as a project, then
`tq sync` / enable / `tq wait` — see that folder’s README).

One-off without writing YAML first:

```bash
tq run --project myproject --ram 8 --vram 4 -- python train.py --epochs 50
```

Optional Windows toasts: `uv sync --extra toast`. Autostart:
`scripts/install_tq_autostart.ps1`.

## Docs

| Audience | Start here |
|----------|------------|
| Humans | [docs/README.md](docs/README.md) · [Quickstart](docs/operators/quickstart.md) · [Web UI](docs/operators/web-ui.md) · [CLI](docs/operators/cli.md) · [Docker](docs/operators/docker.md) · [Training tools](docs/operators/runners.md) |
| Agents | [AGENTS.md](AGENTS.md) · [MCP](docs/mcp.md) · [Skill pack](docs/agents/TQDAEMON_SKILL.md) · [Cookbook](docs/agents/task-script-cookbook.md) · [llms.txt](llms.txt) |

**Advanced:** [Project messages](docs/messaging.md) · [Security & privacy](docs/security.md) · [Task standards](docs/task_standards.md) · [Scheduler](docs/scheduler.md) · [Workers](docs/WORKER_SETUP.md)

## Transparency

We do **not** phone home. Public signals are GitHub stars (badge above) and,
after a PyPI release under a distinct package name, download counts you can
verify yourself. Maintainers may use GitHub Traffic Insights (clones ≠ installs).
Details: [docs/security.md](docs/security.md#privacy--telemetry).

Not Celery, Kubernetes, or CI. Unrelated to the 2011 AMQP/Debian
[rojkov/taskqueue](https://github.com/rojkov/taskqueue) (simpletaskqueue).

## License

MIT — see [LICENSE](LICENSE) · [Changelog](CHANGELOG.md)

## Verify

```bash
pwsh -File scripts/ci.ps1
```
