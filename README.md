# tqdaemon

<!-- mcp-name: io.github.wwylon/tqdaemon -->

[English](README.md) | [Polski](README.pl.md) | [中文](README.zh.md) | [العربية](README.ar.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/wwylon/tqdaemon/actions/workflows/ci.yml/badge.svg)](https://github.com/wwylon/tqdaemon/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/tqdaemon)](https://pypi.org/project/tqdaemon/)
[![Latest tag](https://img.shields.io/github/v/tag/wwylon/tqdaemon?label=version)](https://github.com/wwylon/tqdaemon/tags)
[![tqdaemon MCP server](https://glama.ai/mcp/servers/wwylon/tqdaemon/badges/score.svg)](https://glama.ai/mcp/servers/wwylon/tqdaemon)

**Your coding agent starts a 40-minute build, a test suite and a training run at once.** tqdaemon queues them on your
own computer, starts each one when there is room, and tells the agent when it is done.

![The tqdaemon web page: builds and tests running, GPU jobs waiting for memory](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/demo.gif)

Free and open source, Windows and Linux, no account.
**[tqdaemon.dev](https://tqdaemon.dev/)** · [Guides](https://tqdaemon.dev/guides/) · [Docs](docs/README.md) ·
[Compared with cron, Celery, Slurm and others](docs/comparison.md)

## First job in a minute

```bash
uv tool install tqdaemon          # or: pipx install tqdaemon
cd path/to/your/project
tq init                           # registers this folder as a project
tq start                          # starts the daemon; web page: http://127.0.0.1:8765
```

**With a coding agent.** For Claude Code:

```bash
claude mcp add tqdaemon --scope user -- tq mcp
```

Then ask it to queue long builds and tests. It hands a job over with `submit_task` and gets one answer from
`wait_for_task`: done, failed, or why not yet. [Cursor and other agents](#other-agents).

**From the command line:**

```bash
tq run --ram 8 --vram 4 -- python train.py
tq why <project>/<task>           # what is it waiting for?
```

## What you get

### Your agent stops babysitting

A long build no longer blocks the chat or runs into the next one. The agent hands it over, keeps working, and gets the
reason in plain words when a job can't start yet, so it doesn't guess or try again and again.

### Jobs wait instead of crashing

A job starts only when the CPU, memory and GPU memory it needs are free. If they are not, you see what it waits for.

![A waiting job: it needs 6 GiB of GPU memory and 1.8 GiB is free](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/why.png)

### You know when things will be done

Every project on one timeline, with the expected plan for what is still waiting.

![Timeline with running jobs and the expected start and end of waiting ones](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/timeline.png)

<details>
<summary><strong>More pictures:</strong> compare runs, put one project first, usage per project</summary>

Any number a job prints becomes a chart, next to its earlier runs. Here a test suite is faster than last time:

![Tests passed over time, this run above the previous one](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/metrics.png)

Move one project ahead for a while. Running jobs are not stopped:

![Steering page: web-shop first, video slowed down, data only when idle](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/steering.png)

What each project used, and what the queue will need next:

![CPU hours per project and day, with a forecast](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/usage.png)

</details>

## Is it for you?

**Yes,** if long jobs, GPU jobs or coding agents share one computer. More computers in your network are optional.

**No,** if you need a job queue inside a web application, a scheduler for a cluster, or CI.

## What it can do

<!-- features:start -->

| Feature | What it does |
|---|---|
| [Starts a job only when it fits](docs/features.md#starts-a-job-only-when-it-fits) | Admits work on declared and measured CPU, RAM and GPU memory, so jobs wait instead of crashing the machine. |
| [GPU temperature limit](docs/features.md#gpu-temperature-limit-since-0130) | New GPU jobs wait while a GPU is at or above your limit and start again when it is 3 degrees cooler. |
| [Night-only jobs](docs/features.md#night-only-jobs-since-0130) | A job with a run window starts only inside those local-time hours and waits otherwise. |
| [Says why a job is waiting](docs/features.md#says-why-a-job-is-waiting-since-0112) | `tq why` and `tq explain` name the exact blocker (RAM, VRAM, lock, dependency, window) in one line. |
| [Automatic queue ordering](docs/features.md#automatic-queue-ordering-since-0120) | On top of project priorities, nearly-done and short jobs go first, busy projects get fewer slots and CPU is shared fairly. Weights are in Settings. |
| [Checkpoint and restart](docs/features.md#checkpoint-and-restart) | Jobs that save checkpoints are stopped cleanly and resumed later instead of starting over. |
| [Built for coding agents](docs/features.md#built-for-coding-agents) | An MCP server lets Claude or Cursor submit a job and wait for it, with a structured reason when it cannot start. |
| [Alerts to Telegram, Slack and Discord](docs/features.md#alerts-to-telegram-slack-and-discord-since-0130) | Webhook channels with ready formats for Slack, Discord, Telegram and ntfy, plus signed generic JSON. |
| [Put one project first](docs/features.md#put-one-project-first-since-0200) | Boost, slow down or hold a whole project for a while, see beforehand when each queue would be done, and never stop a running task. |
| [Every metric value of a run in one chart](docs/features.md#every-metric-value-of-a-run-in-one-chart-since-0200) | Click a curve to see all values a run printed, compare earlier runs, zoom, smooth and follow it live. |

**New in 0.21.0:** Says when the GPU is slowed down. Everything it can do: [docs/features.md](docs/features.md).

<!-- features:end -->

## Other agents

Cursor: put this into `~/.cursor/mcp.json`.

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

Claude Code, with your name on the tasks it starts:

```bash
claude mcp add tqdaemon --scope user \
  -e TQDAEMON_HOME="$HOME/.tqdaemon" -e TQ_OPERATOR=YOU -- tq mcp
```

All tools: [docs/mcp.md](docs/mcp.md). A ready skill that teaches an agent when to use the queue:
[docs/agents/TQDAEMON_SKILL.md](docs/agents/TQDAEMON_SKILL.md).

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

## How it is built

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

## Privacy

tqdaemon sends nothing out. Everything stays in one folder on your computer, and it works offline. Alerts to your phone
or chat are off until you set them up. Details: [docs/security.md](docs/security.md#privacy--telemetry).

Unrelated to the 2011 AMQP/Debian project [rojkov/taskqueue](https://github.com/rojkov/taskqueue) (simpletaskqueue).

## License

MIT, see [LICENSE](LICENSE) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)
