# Features

What tqdaemon can do, grouped by what you need it for. Each entry says which version added it and links to
the page that explains it. This page is generated from [`features.yaml`](features.yaml); edit that file.

## Safety and admission

### Starts a job only when it fits

Admits work on declared and measured CPU, RAM and GPU memory, so jobs wait instead of crashing the machine. [Details](scheduler.md).

```text
resources: {cpu_cores: 4, ram_gib: 16, gpu_vram_gib: 8}
```

### Waits for GPU weights to finish loading

Reserves the memory a job is still loading, so the next job does not collide with it. [Details](scheduler.md).

### Frees the GPU from idle Ollama models *(since 0.11.0)*

An opt-in setting asks resident Ollama models to unload before a GPU job that is blocked on VRAM. [Details](scheduler.md).

```text
tq config set ollama_unload_url=http://127.0.0.1:11434
```

### GPU temperature limit *(since 0.13.0)*

New GPU jobs wait while a GPU is at or above your limit and start again when it is 3 degrees cooler. [Details](scheduler.md#run-window-and-thermal-guard).

```text
tq config set gpu_temp_max_c=80
```

### Night-only jobs *(since 0.13.0)*

A job with a run window starts only inside those local-time hours and waits otherwise. [Details](task_standards.md).

```text
run_window: "22:00-07:00"
```

### Says why a job is waiting *(since 0.11.2)*

`tq why` and `tq explain` name the exact blocker (RAM, VRAM, lock, dependency, window) in one line. [Details](operators/cli.md).

```text
tq why myproject/train
```

### GPU leases for interactive work *(since 0.11.0)*

Run a one-off GPU command under the same admission as queued jobs. [Details](operators/cli.md).

```text
tq gpu run --vram 3 -- python demo.py
```

### Jobs that wait for approval

A job marked this way stays queued until you or an agent approves it. [Details](task_standards.md).

```text
requires_approval: true
tq approve myproject/deploy
```

### Named resource pools

Limit how many jobs share something countable, such as an API quota. [Details](task_standards.md).

```text
tq config set pools=hf_api=2
```

### Pause on battery or a hot CPU

New jobs wait while the machine runs on battery or the CPU is above your temperature limit. [Details](operators/config-reference.md).

```text
tq config set pause_on_battery=1 cpu_temp_max_c=85
```

### Holds new jobs while the machine is slow *(since 0.14.1)*

When the computer is so busy that the daemon itself answers slowly, new jobs wait; running jobs keep going. [Details](operators/config-reference.md).

```text
tq config set slow_host_sec=2
```

## Ordering

### Automatic queue ordering *(since 0.12.0)*

On top of project priorities, nearly-done and short jobs go first, busy projects get fewer slots and CPU is shared fairly. Weights are in Settings. [Details](scheduler.md).

### Job dependencies

A job starts only after the jobs it depends on completed. [Details](task_standards.md).

```text
depends_on: [preprocess]
```

### Urgent jobs can pause long ones *(since 0.17.0)*

A long job that opts in with preemptible: true is asked to save and exit when a job 10+ priority points higher waits for its room, then resumes from its checkpoint. Off until preempt_enabled=1; until then the daemon only logs what it would pause. [Details](scheduler.md).

```text
preemptible: true
resume_args: [train.py, --resume]
```

### Stops the cheapest job when it must stop one *(since 0.12.0)*

After a lowered limit the scheduler stops the job that is cheapest to lose, counting checkpoints and how close it is to finishing. [Details](scheduler.md).

## Restart and recovery

### Checkpoint and restart

Jobs that save checkpoints are stopped cleanly and resumed later instead of starting over. [Details](task_standards.md).

```text
execution_semantics: checkpointable
```

### Restarts after a lowered limit *(since 0.12.0)*

A job stopped because you lowered a running-task limit is queued again and restarts when there is room. [Details](scheduler.md).

### Restart the daemon without losing work *(since 0.11.0)*

Drain mode stops new starts while running jobs finish, and a hand-over keeps running jobs alive across a daemon restart. [Details](scheduler.md).

```text
tq drain on
tq stop-daemon --keep-runs
```

### Waits for a file that is being rebuilt *(since 0.12.0)*

A job whose command or required file is missing stays queued and starts when it appears, instead of failing. [Details](errors.md).

### Retries with backoff

Failed jobs can retry up to a limit, with exponential waiting between attempts. [Details](task_standards.md).

```text
max_attempts: 3
retry_backoff_sec: 60
```

### Stops stalled jobs

A job that prints nothing for the time you set is stopped. [Details](task_standards.md).

```text
progress_timeout_sec: 1800
```

### Re-queues jobs killed from outside

After a daemon start, safe-to-repeat jobs that Windows ended from outside are queued again. [Details](task_standards.md).

### No endless time-limit retries

A job that keeps hitting its time limit without getting further is not retried for ever. [Details](errors.md).

### Browse and restore checkpoints *(since 0.18.0)*

List checkpoint files for a project in the task drawer and restore one over another path. [Details](operators/web-ui.md).

## Agents and MCP

### Built for coding agents

An MCP server lets Claude or Cursor submit a job and wait for it, with a structured reason when it cannot start. [Details](mcp.md).

```text
submit_task / wait_for_task / why_not_running
```

### Queue plan and bulk archive tools *(since 0.12.0)*

Agents can read the scheduler's order with its score breakdown and archive old tasks (dry run by default). [Details](mcp.md).

### Safe retries of submissions

A client key makes a repeated submit return the existing task instead of a duplicate. [Details](mcp.md).

### Agent skill pack *(since 0.11.2)*

A ready skill file tells an agent when to queue work, how to wait and what not to do. [Details](agents/TQDAEMON_SKILL.md).

### The likely cause of a failure

Diagnostics return the lines that name the error, so nobody has to read the whole log. [Details](mcp.md).

```text
tq diagnose myproject/train
```

### Facts about result files

Over MCP, task results list each declared artifact with size and checksum, and include small text files. [Details](task_standards.md).

### 18 MCP tools that explain themselves *(since 0.15.0)*

17 task-shaped MCP tools, each with a title, safety hints and a when-to-use line, so agents and directories like Glama pick the right one. [Details](mcp.md).

## Alerts

### Project messages *(since 0.11.0)*

tqdaemon tells each project about failed tasks, odd resource hints and YAML warnings, and the project chooses where they land. [Details](messaging.md).

### Weekly clean-up request for old failures *(since 0.12.0)*

Each project gets one message a week listing failed tasks older than a week, with the commands to archive, park or retry them. [Details](messaging.md).

### Alerts to Telegram, Slack and Discord *(since 0.13.0)*

Webhook channels with ready formats for Slack, Discord, Telegram and ntfy, plus signed generic JSON. [Details](messaging.md).

```text
format: telegram
```

## Operations

### Web dashboard

Live queue, resources, logs, timeline and settings in the browser, with no build step and no cloud. [Details](operators/web-ui.md).

### One-line jobs *(since 0.11.2)*

Queue a command without writing a YAML file. [Details](operators/cli.md).

```text
tq run --ram 8 --vram 4 -- python train.py
```

### Register a project with one command *(since 0.13.1)*

Run tq init in a folder and it becomes a project with its own queue folder. [Details](operators/cli.md).

```text
cd path/to/your/project
tq init
```

### Per-job CPU priority *(since 0.12.0)*

A job can run at normal, below-normal or idle priority, so a background run does not slow your desktop. [Details](task_standards.md).

```text
cpu_priority: idle
```

### Remote workers on your LAN

Other machines can join as workers and take jobs placed by the same queue. [Details](WORKER_SETUP.md).

### Rename a project with its history *(since 0.11.0)*

Tasks, runs and settings move with the new name. [Details](operators/cli.md).

```text
tq project rename old new
```

### Runs in a container

Files to build the daemon and web UI as a Docker image; tasks run inside the container. [Details](operators/docker.md).

```text
docker compose up -d
```

### Compare two runs

See what changed between runs: arguments, git state, resources and metrics. [Details](operators/cli.md).

```text
tq diff myproject/train
```

### Records the code version of each run

Every run stores the git commit and whether there were uncommitted changes. [Details](operators/cli.md).

### Queue a command and watch it

Queue a one-off command and stay attached to it. [Details](operators/cli.md).

```text
tq run --follow -- python train.py
```

### A final step after a parameter sweep

One extra job runs after every job of a matrix has finished. [Details](task_standards.md).

```text
matrix:
  seed: [0, 1, 2]
  reduce: {command: python, args: [merge.py]}
```

### Cap how much of a sweep runs at once *(since 0.14.0)*

A matrix may say how many of its jobs run at the same time. [Details](task_standards.md).

```text
matrix:
  seed: [0, 1, 2, 3, 4, 5, 6, 7]
  max_parallel: 2
```

### Jobs report their own numbers

A local job writes metrics to the file named by TQ_METRICS_PATH and they appear with the run. [Details](task_standards.md).

### Steady on a busy machine *(since 0.16.0)*

Starts in seconds, keeps scheduling without stalls when the host is loaded, and Ctrl+K searches every task. [Details](scheduler.md).

### Per-operator quotas *(since 0.18.0)*

Cap how many jobs one agent or person can run at once, and how much GPU or wall time they use in a day. [Details](scheduler.md).

### Clone a task and tweak it *(since 0.18.0)*

Copy a task from the drawer or CLI, override RAM, VRAM or priority, and queue the copy. [Details](operators/cli.md).

### Project templates *(since 0.18.0)*

tq init --template scaffolds pytest, cmake, ml-train, llm-batch, ffmpeg or whisper queues. [Details](operators/cli.md).

### A queue page sorted by what needs you *(since 0.19.0)*

Running, waiting, interrupted, failed and finished tasks in their own foldable sections, with the reason for waiting and a button that fixes it. [Details](operators/web-ui.md).

### Tells you when the daemon is down *(since 0.19.0)*

tq list, why, metrics and wait warn that the daemon stopped instead of showing old states as live. [Details](operators/cli.md).

### Put one project first *(since 0.20.0)*

Boost, slow down or hold a whole project for a while, see beforehand when each queue would be done, and never stop a running task. [Details](operators/web-ui.md).

### Usage and forecast per project *(since 0.20.0)*

CPU, GPU and running time per project over any period, compared with the time before, plus what the queue will need next. [Details](operators/web-ui.md).

### Every metric value of a run in one chart *(since 0.20.0)*

Click a curve to see all values a run printed, compare earlier runs, zoom, smooth and follow it live. [Details](operators/web-ui.md).

### What the computer itself was doing *(since 0.20.0)*

tq report host shows when heat, power or memory held tasks back and how many cores are really worth using. [Details](operators/cli.md).

### Says when the GPU is slowed down *(since 0.21.0)*

Each GPU run records power draw, power limit and the seconds the driver slowed the card for power or heat, and a message tells you when the limit is lower than normal. [Details](operators/web-ui.md).
