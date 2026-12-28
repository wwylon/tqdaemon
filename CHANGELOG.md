# Changelog

All notable changes to this project are documented here.
Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
this project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.21.1] - 2026-12-28

### Fixed
- On remote workers, a task that asks for GPU memory runs at `normal` CPU priority unless its YAML says otherwise, as it already did on the master and as the documentation says.
- A daemon or worker started by a coding agent no longer hands the agent's session settings to tasks. Among them were the session's access tokens and `NoDefaultCurrentDirectoryInExePath`, with which Windows does not find a program given by a relative path with forward slashes (`WinError 2`). Restart the daemon to apply it.

## [0.21.0] - 2026-12-27

### Added
- GPU runs record why the card was slow: power draw, power limit and clock per sample, and per run the seconds the driver slowed the clock for power or heat (`throttled_sec`), `avg_power_w`, `power_limit_w` and `power_default_w`. Shown in the task panel, `tq metrics`, `GET /api/runs/<id>` and MCP `task_result`. Local runs with NVML only.
- `tq doctor` warns when the daemon's Python lacks `nvidia-ml-py` on a computer with an NVIDIA GPU, with the command to install it.
- Message `run.gpu_throttled`: a busy GPU whose power limit is below normal, once per project and limit.

### Changed
- The low GPU use warning suggests a larger batch or data in RAM or on the GPU before more loader processes.
- The web UI is called tqdaemon in its sidebar, title and help (was "Task Queue").
- README and tqdaemon.dev: coding agents first, new pictures made from invented data, a guides page and a guide for Claude Code.

### Fixed
- `tq why`, `tq plan` and "Why not running?" counted the memory of running tasks twice (measured use plus declared need) and could say that a task needs more than it does.
- Timeline and usage forecast respect `gpu_vram_limit_gib`: two GPU tasks that do not fit together are no longer shown side by side.
- "This computer" in the sidebar counted every running task as one CPU core.

## [0.20.0] - 2026-12-25

### Changed
- `/api/usage`: the field `gpu_hours` (video memory in GiB × hours) is now called `vram_gib_hours`; `gpu_run_hours` and `gpu_busy_hours` are real hours.

### Added
- Usage page: CPU core-hours, GPU hours and running time per project for today, 1 to 90 days or your own dates, with totals and sorting. Graphs show the hours or the share of each project over time with the expected hours after "now", small graphs and the change against the period before for every project, the busy hours of the week, and forecasts next to what happened (`GET /api/usage/graphs`). `tq report usage` prints the numbers.
- Timeline: predicted CPU, GPU and running time per project for the tasks to come, and a strip with the expected load. `tq report usage --next 24h` prints it; `--accuracy` compares the daily forecasts with what happened. Schema 50.
- Steering (Machine → Steering, `tq steer`, `POST /api/project-steer`): put a project First, Boost, Throttle, Only when idle or Hold, until you end it, for a time, or until its queue is empty; First and Boost can allow more tasks at once than the project's own limit. Running tasks are never stopped by it. The page shows the effect on the forecast before you apply it.
- Task details: click a metric curve for a big chart with every value of the run, earlier runs, zoom, smoothing and log scale (`GET /api/runs/<id>/series`).
- Web queue: the project list follows the other filters. With "running" chosen it holds only projects with a running task, each with its number of tasks ("render-farm (53)"); the chosen project always stays in the list. `/api/queue` returns `project_counts`.
- The daemon records once a minute what the computer reports: CPU load, speed and power, memory commit, disk load and whether somebody is at the keyboard (only seconds since the last input and "locked"; no program names; kept 60 days on this computer, and not in the health API). Schema 49. Most of it is Windows only.
- `tq report host` shows when the CPU is full or slowed down by heat or power, how close Windows came to refusing memory, when you are usually away, how much longer tasks take next to others, and from how many cores on running more brings no more work.
- `tq doctor` and the hardware panel show CPU power, speed against the best seen, memory commit and what the cores are really worth (performance, efficient and low-power cores).
- Limits, all off by default: `commit_limit_pct` and `cpu_speed_min_pct` hold new starts while memory is almost all promised or the CPU is full and slowed down; `cpu_capacity_mode: weighted` counts hyper-threads and efficient cores as less than a full core.

### Fixed
- Web queue: a task waiting for RAM or CPU was labelled "VRAM".
- CPU time of a run was counted twice when one of its processes was missed for a moment (up to 144 core-hours in one hour on 22 threads); it also counted against the project in fair-share scheduling. On Windows the exact total of the job is used now, which includes short-lived processes that sampling missed (about a quarter of the CPU time of a task that replaces its workers every few seconds).
- Running time of a project no longer disappears from its statistics when a task is removed (recorded per hour from this version on).
- `tq why` showed percent of the whole computer as "cores".
- `tq wait` keeps waiting when tqdaemon is updated meanwhile; an update that changed the database made it exit 1 ("failed") although the task was still queued.

## [0.19.0] - 2026-12-23

### Added
- `tq deps [project] --dead [--drop]` lists queued tasks that can never start because a dependency is disabled, cancelled or missing, and removes that dependency from the YAML on request (`drop_dependencies` in the patch API).
- `tq report` shows the hours of work lost after the last checkpoint, by cause.
- `tq doctor`, `tq config set` and the settings API say when a memory limit contradicts its partner or has no effect (RAM soft limit at or above the hard one; VRAM hard stop with `gpu_limit_pct: 100`).
- Advice `hint.ram_stops` when the RAM limit stopped the same task 3 times in 14 days.
- `tq doctor` and the daemon log say when the computer restarted; `/api/health` reports API latency and the daemon's own YAML cache.

- The daemon writes one line a week with its own speed and RAM stops to `~/.tqdaemon/health_baseline.jsonl`; `tq doctor` compares with the last one.
- Web menu shortened from 16 entries to six (Queue, History, Timeline, Messages, Machine, More); related pages are tabs of a section. The Dashboard is merged into the Queue and Machine pages (`?page=dashboard` opens the Queue), and the menu always shows the load of the computer.
- Web filters are kept on refresh on every page: worker, History status, search and sort, Timeline range, Deps statuses and focus, Tasks search, Usage range and project, Messages switches.
- Web queue sections (Running, Waiting, Interrupted or stopped, Failed, Finished; the interrupted and failed ones sorted by project) fold and open with a click on the heading; the choice is remembered.
- Web queue page redesigned: tasks grouped under Running / Waiting / Failed or interrupted / Finished headings, compact rows with the main actions only, a shared wait reason said once, one row of status tabs with everything else behind **Filters**, a **Needs you** line instead of the header counters, and task details beside the list on wide windows. `grouped=1` on the queue API gives the same order.
- Web queue: opens on "open" tasks (everything except completed, disabled and cancelled; `status=open` in the API). The project bar shows the selected, busy and failing projects; the rest are behind "+N more" with a search box.
- Web messages: the badge counts only messages a person has to act on, similar messages fold into one row, and news is hidden until asked for. Messages that no longer matter are closed hourly (see `docs/messaging.md`).
- The page keeps working while the daemon is still an older version (after an update, before the restart).
- Web on phones: a bottom bar with labelled pages instead of the icon rail, and the queue filters behind one button.
- Web queue: a button next to a wait reason removes a dead dependency, opens the limit that blocks, or shows what uses the GPU.
- Web resources: RAM and VRAM bars mark the soft and hard limits and say when a limit has no effect.

### Performance
- Starting a task no longer waits for `git` (one call instead of three, off the scheduler tick).
- `tq validate` reads task files with 8 threads.
- Each web thread's database page cache is 16 MiB instead of 64.
- Metric curves of runs older than 30 days are thinned to 12 points (final values are kept).

### Fixed
- `tq list`, `tq why` and `tq metrics` showed old states as live while the daemon was down. They now print a warning with the time it went down (on stderr; `daemon_down` in the JSON of `why` and `metrics`, and in MCP `why_not_running` and `wait_for_task`), and `tq wait` ends after 60 s without a daemon with its own exit code 4 (`--raw-exit`: 125).
- The hard RAM limit stopped small tasks although a program outside tq held the memory, so work was lost and nothing was gained. Tasks are now stopped only when that brings the host under a limit; otherwise the log and the wait reason name the outside program.
- An exclusive task could wait for hours while GPU tasks of lower priority kept starting: `gpu_first` put the next GPU task ahead of it each time the GPU became idle. An exclusive task that is first by priority now stays first.
- `tq restart` could leave the queue down: an open web page kept the stopped daemon's process alive, it held the web port and the new daemon could not start. The daemon now ends at once after its shutdown, and `tq restart` ends an old process that stays.
- A task that ended while no daemon was running was recorded as stopped by its time limit when the daemon came back late; its own exit code counts now.
- `tq submit` changed the line endings of the project's YAML to CRLF on Windows, which made the repository dirty.
- Windows shutdown: the daemon kept starting waiting tasks while Windows closed, and each failed at once. Now nothing starts, and the tasks Windows ended are `interrupted` instead of `failed`.
- A task with `idempotent: false` in its YAML was killed and started again after the computer slept, and restarted after a daemon stop. It now keeps running after a wake, and tq never starts it again by itself. Tasks that do not write the key restart as before.
- GPU warnings ("asked for GPU memory but uses none", "GPU mostly idle") fired seconds after the start when `settle_window_sec` was 0, before a program had loaded its model. They now wait 10 and 3 minutes, a mostly idle GPU is not reported for a model under 0.5 GiB, and work inside WSL, which tq cannot measure, is no longer reported as unused.
- A `checkpointable` task that failed started over on the next retry; it now continues with `resume_args`. `tq retry` says which arguments it will use, and `--fresh` starts over.
- `tq sync` says that its total counts added or changed tasks, `tq logs` says when the log is empty, and the refusal to write without a daemon says that the daemon is not running.
- With `auth_token` set and the local bypass off, the daemon's self-check took "401" for a hung web server.
- `cache: content`: changes inside a directory listed in `requires_paths`, in `env:`, or beyond the first 64 MB of a file were not noticed; inputs changed while the task ran counted as already used; a run with one-off arguments (`tq retry --set`) counted as the task's result; and a skipped run did not trigger `on_complete`. Inputs are now hashed before the start and off the scheduler tick. Each such task runs once more after the upgrade.
- A task YAML read while it was being saved could be reported as `spec.invalid` ("empty or not a mapping") when its file time was a few milliseconds ahead of the clock.
- Web resources: CPU, RAM and VRAM limits always showed "unlimited".
- `tq patch` and the web editor rewrote a CRLF task YAML with LF line ends, so git showed the whole file as changed.
- `task.blocked_long` was sent again on every reason wording change; it now speaks once per reason and names the dead dependency.
- The daemon's own `TQ_OPERATOR` no longer becomes the owner of every task it starts, and a task's `env:` cannot override the variables tq sets.
- API usage counted in the last minute before a daemon stop was lost; a log line without a line end could grow in memory without limit.
- The 0.18.0 content cache skipped every `idempotent` task whose command, args and `requires_paths` files were unchanged, even when its real inputs (env, databases, network data) had changed: runs ended as `tq.run.cache_hit` in 0 s. The cache is now opt-in with YAML `cache: content` (needs `idempotent: true`), and an explicit retry (`tq retry`, web UI, MCP) always runs. Schema 48 (`tasks.content_cache`, `tasks.cache_bypass`).
- A run that tq re-queues by itself (transient failure with `max_attempts`, `auto_retry_on_cap`, frozen restart) is no longer announced as failed first: no failure alert, no `on_fail`, and `tq wait` keeps waiting. Subscribers get `task.retrying` instead. Remote runs now follow the same `max_attempts` rule.
- A stop you request is no longer turned into a wall-clock cap (and re-queued by `auto_retry_on_cap`) when the cap passes while the task is stopping, locally or on a worker.
- A missing `artifacts_required` file is alerted and logged as a failure, not as success, and is now checked on remote workers too.
- After a reboot, a task whose old process ID now belongs to another program is re-queued instead of being left `interrupted` with "orphan still alive".
- tq no longer restarts an `execution_semantics: at_most_once` task by itself after a local run was lost or stopped early (daemon crash, reboot, sleep, shutdown, RAM/VRAM/limit stop, transient failure): it becomes `unknown`, `interrupted` or `failed` and waits for `tq retry`. Local `non_idempotent` tasks (the default) are still re-queued, which `docs/task_standards.md` now says.

### Changed
- GPU inventory comes from NVML (nvidia-smi stays the fallback) and is refreshed on its own thread, so a slow driver or a paging host no longer holds the scheduler tick (hardware refresh was 4.9 s at p95). NVML readings no longer count driver-reserved memory as used, and callers that need a GPU reading at the same time share one probe.
- Timeline forecast at 10k tasks with long run histories: 120 s to 4 s (resource estimates look up each YAML file's and group's history once, not once per task). Queue `sort=order` on a large project: 0.75 s to 0.13 s per page.
- Retry: re-queuing a task and stopping its running dependents commit together; a failed batch retry no longer rolls back the caller's earlier writes.

## [0.18.1] - 2026-12-21

### Fixed
- `tq list --json` showed `auto_retry_on_cap: false` and `max_auto_retries: 20` for every task (the query never read them); `tq patch` now accepts `auto_retry_on_cap` and `max_auto_retries`.
- Windows: a Python task started from a different tqdaemon checkout than the daemon's kept one console-hook folder on `PYTHONPATH`; the hook now drops every copy of it.

## [0.18.0] - 2026-12-17

### Added
- Per-operator quotas (`operator_max_running`, `operator_max_gpu_hours_day`, `operator_max_failed_day`, `operator_max_wall_hours_day`) so one `started_by` cannot fill the machine; blocked starts use `tq.block.operator_quota`.
- Content-addressed skip for idempotent tasks when inputs, command and env match the last green run (`tq.run.cache_hit`).
- Failure-signature classifier with opt-in smart retry for transient OOM/CUDA failures (`max_attempts`).
- Checkpoint browser: `GET /api/checkpoints`, restore via `POST /api/checkpoints/restore`, and a Checkpoints tab in the task drawer.
- `tq clone` / MCP `clone_task` and a drawer Clone… modal with RAM/VRAM/priority overrides.
- `tq init --template` gallery (pytest, cmake, ml-train, llm-batch, ffmpeg, whisper).
- `prefer: local | remote | any` affinity (fills `dispatch` when omitted).
- `tq worker why` / `/api/worker-accept` — why a worker cannot take a task.
- MCP operation contracts (`tqdaemon/contracts.py`) as the schema source for core agent tools (submit/wait/result/plan/clone/stop/hold/approve/unhold/retry).
- Shared `evaluate_task` used by the live tick, `tq plan`, and `tq why`.
- `tq wrap` as a zero-config alias of `tq run` (infer project/cwd; `--ram` / `--gpu`).
- Artifact facts (size, sha256, small inline summary) on `wait_for_task` / `task_result`.
- Lease holder identity (host + instance + epoch CAS) and stronger route-security / query-count tests.

### Fixed
- Round-16 reliability fixes F-418–F-430 (admission, sync, and worker edge cases).
- Ruff import order on several modules so the public CI gate stays green.

## [0.17.0] - 2026-12-16

### Added
- Project messages say when to expect a run to end: `task.started` gives the expected end (median of earlier runs, else the wall-clock cap), and `project.limit_hit` / `task.blocked_long` say when the project's first running task should end.
- Task YAML `preemptible: true` (plus `preempt_mode`, `preempt_min_priority_gap`, `preempt_max_per_day`, `preempt_min_runtime_sec`): a long run may be paused for a task 10+ priority points higher and resumed from its checkpoint. Off by default: with `preempt_enabled=0` the daemon only logs `would preempt` and `tq why` shows it; `tq config set preempt_enabled=1` makes it pause the run (cooperative suspend, `stopped` / `tq.stop.preempt`, restart with `resume_args`, at most one pause per `preempt_cooldown_sec`) and tells its project with the new `task.preempted` message. A victim must hold enough of the blocking resource to make room, and is paused at most `preempt_max_per_day` times a day. `preempt_mode: at_checkpoint` adds `mode` and `deadline` to the suspend control file and waits `preempt_checkpoint_wait_sec` (default 900) before the forced stop. A task whose pauses ended twice in a week without exit 75 is no longer preempted. The web UI shows a `preemptible` chip. Schema 44 (`tasks.preempt`).
- Clients: `tq_client.on_suspend(fn)` runs `fn` just before a cooperative suspend exits 75 (save your checkpoint there); `suspend_request()` returns the pending suspend's `mode` and `deadline`. C++: `tq::on_suspend`, `tq::suspend_mode`.
- New messages `run.gpu_unused` and `run.gpu_low_util` (warn, once per run): the GPU warnings that only reached daemon.log now reach the task's project.
- Task YAML: a warning when `resume_args` does not start with `args[0]` (it replaces `args` on a resume, so a bare `['--resume']` drops the command).
- New message `task.overdue` (warn, once per run): a run has taken 1.5x its usual time (tasks that usually take under 5 minutes are skipped).

### Changed
- A task with `gpu_vram_gib` > 0 runs at `normal` CPU priority unless its YAML sets `cpu_priority` (below normal starved the CPU side of GPU jobs on hybrid CPUs).
- `platform.shutdown` goes only to projects with a running task and names those tasks, instead of to every project.

## [0.16.0] - 2026-12-15

### Added
- Web UI: the Ctrl+K palette searches every task in every project, not just the loaded queue page (task id or description; `project/text` narrows by project).

### Changed
- Windows: the host RAM walk reads every process from one system call instead of psutil per process. On a host with ~750 processes a walk took ~8 s (6 s of CPU), never finished within its 1 s budget, and so fell back to physical used; it now takes ~0.1 s and finishes. Daemon CPU drops accordingly.
- The daemon no longer reads every queue YAML before it starts: the web UI and scheduler come up at once, and the full read is spread over scheduler ticks (2 s each). After a cold boot the old blocking read of ~4,000 files took about 15 min.
- The daemon keeps working on a busy host. Process, GPU and host-RAM sampling run on their own thread
  (`sample_off_tick`, default on), so a paging or saturated machine no longer stalls scheduling for minutes.
  HTTP endpoints (`/api/status`, `/api/health`, `/api/capacity`) answer from memory instead of walking
  processes or running nvidia-smi per request.
- A YAML change re-reads only its own project; the full re-read of every project runs every 10 min while the
  file watcher works (60 s without it).
- The daemon runs above its tasks on Windows (`daemon_cpu_priority`, default `above_normal`).
  `task_cpu_priority: normal` now sets NORMAL explicitly instead of inheriting the daemon's class.
- Starting a task on Windows resumes it with one call instead of scanning every thread on the host
  (about 1 s per start on a busy machine).
- GPU memory, utilization and per-process VRAM are read in-process through NVML (`nvidia-ml-py`, already a dependency) on every sampling pass; `nvidia-smi` is only the fallback when NVML cannot load. `TQ_NO_NVML=1` turns NVML off.
- The first YAML read after a start is spread over ticks inside a big project too: a project's read stops at the tick's 2 s budget and the next tick goes on from where it stopped. A cold read of a 1,811-file project was one 12 s tick; it is now six ticks of at most ~3 s. Tasks of a deleted YAML are only removed once a read of the whole folder has finished. A file change in a project uses the same budget.
- The periodic full YAML re-read of all projects takes ~0.5 s instead of ~6 s when nothing changed: each project's cache cleanup checked every cached path of every project with `os.path.dirname` (~200k calls a pass); it now uses a plain string split.
- YAML sync lists each queue folder once with `os.scandir` and reuses the listing's file times and sizes, instead of two globs plus two `stat()` calls per file.

### Added
- `tq doctor` and `/api/health` (`daemon` key) show the daemon's own CPU, scheduler-tick timings per phase
  (p50/p95/max) and how often the stall watchdog fired.

### Fixed
- Windows: console programs started by a nested Python in a task (a grandchild under `pythonw`) no longer flash a window. The console hook now passes itself on to each child's own environment; PyInstaller spawns still get no hook, and `site_hooks: false` still turns it off.
- A client talking to a port held by another program now says so even when that program resets the
  connection, instead of a generic "master did not answer".

## [0.15.0] - 2026-12-11

### Changed

- MCP `tools/list` shows 17 task-shaped tools instead of 35: `inspect_task` (summary, why, progress, hint, error codes), `queue_overview` (status, capacity, health, attention, plan, mine), `report` (summary, hygiene, usage), `drain_events` (tasks, messages), `maintain` (archive, hint_reset, sync) and `validate` replace 23 narrower tools; `submit_task` takes `matrix`, `retry_task` takes a selection, `hold_task` takes `action=unhold`. Payloads are unchanged.

### Deprecated

- The 23 replaced MCP tool names still work and return a `deprecated` field naming the replacement; `TQ_MCP_LEGACY_TOOLS=1` lists them. They are removed no earlier than 0.17 (map in `docs/mcp.md`).

## [0.14.2] - 2026-12-10

### Added

- MCP tools are ready for directory listings such as Glama: each has a title, the four annotation hints (read-only, destructive, idempotent, open-world), a "use this when / use X instead" line and a description for every parameter; `glama.json` names the maintainer.

## [0.14.1] - 2026-12-09

### Added

- Slow-host limit: config `slow_host_sec` (default 2, 0 = off). When the daemon's own `/api/status` self-check takes that long twice in a row, no new tasks start while any task runs (`tq.block.host`); four fast checks lift it. Running tasks are never stopped.

### Fixed

- A config default added without a schema change (e.g. `slow_host_sec`) is now used on existing installs; it was only written to the database on a schema bump, so readers saw the key as missing.
- A sync after a daemon start (empty parse cache) re-parses every queue YAML; it held one write transaction for the whole folder, so on a slow or busy disk every other write (`tq submit`, `tq sync`, limit changes in the web UI) failed with `database is locked` for minutes. The scan now commits at least every 0.25 s. Relocate still uses a single transaction.

## [0.14.0] - 2026-12-09

### Added

- `scripts/install-watchdog.ps1` (Windows): a scheduled task that runs `tq start` every few minutes, so a daemon that died during sleep comes back.
- `matrix.max_parallel: N`: at most N expansions of one matrix run at once.
- Webhook `format: ntfy` for push notifications through ntfy.sh or your own server.
daemon.log records how the daemon process ended; native crashes dump every thread's stack.
Web UI: Approve button for tasks waiting for approval (queue and task panel); the task panel shows the likely cause of a failure.
C++ client: `tq::report_metrics()` writes the metrics side file; feature catalogue entries for the unreleased features.
- `requires_approval: true`: each start waits for `tq approve` / MCP `approve_task`.
- Resource pools: `resources.pools: {name: n}` against sizes set with `tq config set pools=name=N` (`tq.block.pool`).
- `TQ_METRICS_PATH`: a task may append JSON lines (progress, checkpoint marks, metrics) to a per-run file instead of printing them.
- `pause_on_battery` and `cpu_temp_max_c` (Linux only) hold new local starts (`tq.block.host`).
- `matrix.reduce` adds a step that runs after every matrix expansion completed.
- `tq diff` also compares command, arguments, environment variable names, git state and metrics, and accepts `project/task_id` for its last two runs.
- `progress_timeout_sec`: stop a local run that prints nothing for that long (`tq.run.stalled`).
- Each local run records the project's git commit, branch and a digest of uncommitted changes (`git_state` in `diagnose`). Database schema 43.
- `tq run --follow` prints the task's output until it settles and exits with its result.
- The dry-run plan (`tq plan`, `why`, MCP `queue_plan`) applies resource locks.
- `diagnose` and task results include `error_excerpt` (the line that names why a run failed); task results report each artifact's size, SHA-256 and, for small text files, content.
- An `idempotent` / `checkpointable` task whose local run Windows ended from outside tq (exit code `0x40010004`) is re-queued at the next daemon start (`tq.run.killed_outside`, at most 3 times in a row).
- Guides: running in Docker, wrapping training and eval tools, and night-only runs.
- `packaging/docker/compose.yaml` requires `TQ_AUTH_TOKEN` from the environment instead of a placeholder token.

### Fixed

- A task YAML with a wrong type for a field (for example `env: true`, `depends_on: 3`, `execution_semantics: [x]`) is rejected with a message naming the field, instead of crashing `tq sync` with AttributeError or TypeError.
- Timeline forecast reads only the tasks it depends on instead of the whole task history, and a project-filtered forecast now sees a completed dependency in another project. Changing a limit-tree set limit applies at once instead of after the config cache expires.
- `auto_retry_on_cap` no longer loops on a task that makes no progress: after two cap hits with no checkpoint and no higher percentage it stays `interrupted` (`tq.run.cap_no_progress`).
- **"database is locked": a project with a YAML that does not parse left every sync inside an open write transaction**, locking out `tq add`, submits and the lease renewal until something else committed.
- `tq status` and `tq doctor` warn when a project's YAML sync stopped on a database lock, until a sync succeeds.
- `tq patch` on a running task no longer reports "did not change" (`enabled: 1 -> 1`): the YAML is saved and applies when the run ends.
- **Windows: `tq stop-daemon` and `tq restart` now shut the daemon down cleanly** instead of killing it, so every start no longer reports a dirty restart. `tq stop-daemon --force` therefore really stops running tasks (with `adopt_on_restart` they used to survive the kill; use `--keep-runs` for that). A daemon that does not answer is still killed.
- Tasks stopped by a daemon shutdown are re-queued, as documented; they were left `interrupted`.
- A sync that hits "database is locked" stops that project's pass instead of waiting the full timeout on every file while submits queue behind it; `tq sync` then reports the incomplete sync and exits 1. The daemon log records thread stacks and the other tq processes (at most every 10 minutes).
- **Windows: output of a Python task's own subprocesses was missing from the log** when they did not redirect it (for example `subprocess.run("pytest")`): the console-hiding hook now passes the task's stdout and stderr on.
- `tq add` fails instead of exiting 0 when no task was registered.

## [0.13.1] - 2026-12-06

### Added

- `tq init [NAME]` registers the current folder as a project and creates its queue folder.
- Site: JSON-LD, FAQ, an OOM guide page, `llms-full.txt`; MCP registry `server.json`.

### Fixed

- **A removed task could come back and run.** `tq remove` left the YAML behind, and the next full scan (daemon restart, or a database upgrade that unblocked a backlog) registered it again. An unchanged YAML of a removed task is no longer registered, and a `non_idempotent` task first seen from a file older than 24 h is not queued until `tq add` or an edit. Schema is 42.
- **Upgrading to 0.12.0 or 0.13.0 broke YAML sync** (`table tasks has no column named expected_duration_sec`): the new columns were added without a schema version bump, so existing databases never got them. Restart the daemon after upgrading.

## [0.13.0] - 2026-12-06

### Added

- Task YAML field `run_window` (`"22:00-07:00"` or a list): the task starts only inside those local-time windows; outside them it waits with `tq.block.window`.
- Thermal guard: config `gpu_temp_max_c` (0 = off) holds new GPU tasks with `tq.block.thermal` while a GPU is at or above the limit, until it is 3 °C cooler; projects get a `project.gpu_hot` message at most hourly.
- Webhook format `telegram` (`token_env` + `chat_id`); the bot token is read from the environment at send time and never stored or logged. Webhook URLs may contain `{env:NAME}`.

### Fixed

- A task YAML deleted while a sync is reading it is now treated as removed, not reported as a `spec.invalid` message.

## [0.12.0] - 2026-12-05

### Added

- Task YAML field `expected_duration_sec`: a duration hint used until the task has run history (ordering, ETA, stop choice).
- `save_checkpoint` (Python and C++ clients) prints `TQ_CHECKPOINT`; the daemon uses the time since the last one as the work a stop would lose.
- Task YAML field `cpu_priority` (`normal` / `below_normal` / `idle`) overrides the global `task_cpu_priority` for one task.
- MCP tools `queue_plan` (scheduler order with score breakdown) and `archive_tasks` (dry-run by default).
- Automatic queue ordering on top of project priorities: nearly-done and short tasks first, fewer slots per busy project, CPU fair share; weights `sched_w_*` in Settings, breakdown in `tq why` / `tq plan`.
- Weekly `project.triage_failed` message asking projects to archive, park or retry failed tasks older than `triage_failed_after_days` (default 7).
- Project messages `advice.no_progress` and `advice.not_restartable` for long runs.
- `tq stop-daemon --stop-tasks`: stop all running tasks (no re-queue), then shut the daemon down.

### Changed

- Stops after a lowered running-task limit (global, project, set) now pick the task cheapest to stop, as RAM stops do, instead of the newest run. The cost also counts `execution_semantics: checkpointable` as restartable, the work lost since the last checkpoint, and how close the task is to finishing.
- A task whose `command` or `requires_paths` file is missing (for example mid-rebuild) now stays queued with `tq.block.command_missing` / `tq.block.requires_paths` and starts when the file appears, instead of failing (local runs).
- A lock error no longer leaves a long-lived connection inside an open transaction: YAML sync rolls back, and every HTTP request rolls back what it left open (logged with the route). Lock warnings show the SQLite error name. `tq health` is red (`daemon not answering`) when the daemon lives but its HTTP API does not answer.
- Tasks stopped because a running-task limit was lowered (or by `limit_decrease_policy=evict`) now end `stopped` / `tq.stop.limit` and restart automatically when there is room (before: `interrupted`, never restarted).
- `gpu_first`: while no GPU task runs, GPU tasks now start before CPU tasks regardless of priority (before: only at equal priority).
- Drain mode ends on the next daemon start (it used to survive restarts).

## [0.11.4] - 2026-12-01

### Fixed

- **Block project** button: freeze/unfreeze now flips the UI immediately; dashboard ETag includes freeze/pause flags so a successful freeze no longer looks stuck for ~10s.

## [0.11.3] - 2026-12-01

### Fixed

- GitHub Pages: `pages.yml` also runs on push to `site/**` (not only manual `workflow_dispatch`), so marketing updates deploy after house publish.

## [0.11.2] - 2026-12-01

### Fixed

- **P6 reservation (F-417):** a top waiting task whose estimate exceeds the host soft RAM/GPU limit no longer holds that footprint forever (demo `needs-big-ram` / why-math no longer starves smaller runnables).
- Demo recorder: lower priority + no P6 for the impossible-RAM scene; CDP screenshots; shorter tour; more resilient navigations.
- Foreign port holder: empty HTTP bodies without `X-TQ-Service` are treated as non-tqdaemon (F-355), not as success.
- Publish/docs gate: `tq run` listed in `docs/surface_map.json`; locale untranslated ratchets updated for frozen zh/ar.

### Added

- **`tq run [--project P] [--ram|--vram|--cpu] -- <cmd…>`** — one-off enqueue without a hand-written YAML (same `/api/cli/add` path as `tq submit`); cwd under a registered root can omit `--project`.
- **`tq explain project/task`** — task RCA (composes `tq why` + diagnose summary); error-code catalog unchanged.
- **Web UI New task** — preset YAML composer (CPU / regression / PyTorch / Ollama) → `POST /api/cli/add`.
- Agent skill pack: [`docs/agents/TQDAEMON_SKILL.md`](docs/agents/TQDAEMON_SKILL.md); Claude Desktop MCP stanza in `docs/mcp.md`.
- Landing ([tqdaemon.dev](https://tqdaemon.dev/)): outcome hero, install tabs, quickstart, use-cases, compare matrix; launch drafts under `plan/external/13/launch/`.

## [0.11.1] - 2026-11-29

### Added

- YAML **`site_hooks: false`** (Windows) skips the `PYTHONPATH` sitecustomize inject that forces `CREATE_NO_WINDOW` on nested `subprocess.Popen` — needed for PyInstaller and similar bundlers. Default hook now also removes itself from `PYTHONPATH` after import so grandchild interpreters do not re-import or bundle it.
- Marketing site at **https://tqdaemon.dev/** (`site/`): brand `tqdaemon`, full-bleed hero, Related links, `CNAME` + canonicals for the custom domain (GitHub Pages).

## [0.11.0] - 2026-11-27

### Audit round 5 (2026-11-26)

- **Web UI.** No inline handlers or `style="…"` attributes left (strict CSP without `'unsafe-inline'`); every view is an ES module that imports what it uses. New failure strip, per-task audit history and metadata tabs in the drawer, saved views, and notifications that are no longer shown twice.
- **Scheduler and workers.** The scheduler loop and admission are split into testable steps; the remote worker is one `Worker` class. A worker's lease fence now terminates a child that ignored a cooperative stop before the lease lapses, so a task can no longer run twice.
- **Behaviour change.** Drain mode no longer stops running tasks: it only stops new starts.

### Added

- **Project messages** (`docs/messaging.md`): tqdaemon can tell a project things (task problems, RAM-hint outliers, YAML warnings, rename/relocate follow-ups) and the **project chooses where**: channels (`dir` = one file per message e.g. an inbox, `webhook` with Slack/Discord formats and HMAC, `jsonl`, `mcp`, `ui`, operator-only `command`) and subscriptions with a mask of kinds/groups plus `min_severity`, set per operator, per project (`.tqdaemon/project.yaml`, safe channels only) and per task (`notify:` in the task YAML). Dedupe, rate limits, `tq messages list|check|test|ack`, MCP `drain_messages` / `ack_message`, `GET /api/messages`. Schema 38; nothing is written outside the tq home unless configured. A **Messages** tab (list, acknowledge, per-project Subscriptions panel), an Atom feed (`/api/messages.atom`), `tq messages subscribe|broadcast`, `toast` and `stdout` channels, and producers for task started/frozen/blocked-long, stalled runs, run anomalies, broken dependencies, sync errors, RAM-hint advice, project paused/frozen/limit/idle and daemon drain/shutdown.

- **GPU leases** for interactive GPU work: `tq gpu run --vram 3 -- python demo.py` waits until the scheduler has the VRAM free, runs the command and releases the lease; `tq lease acquire|release|list` and `/api/leases` for scripts. Leases count like a running task's declared `gpu_vram_gib` and end on release, TTL or when the holder process dies; `tq capacity` lists them.
- **Opt-in Ollama unload** (`ollama_unload_url`): a GPU task blocked on VRAM asks resident Ollama models to unload (`keep_alive: 0`).
- **`tq hint show` / `tq hint reset`** explain and clear a task's RAM hint; the Why? panel and `tq why` show where it comes from. Outlier peaks (more than 3x the next one) no longer set the hint, and a declared `ram_gib` beats sibling/group history.
- **`require_token_local`** makes loopback clients present the API token too; **`cpu_charge_measured`** charges running tasks their measured cores when admitting new ones.
- **`tq archive --task-glob PATTERN`** (and an id-pattern field in the Archive dialog); a bulk archive now runs as a background job (`GET /api/jobs/<id>`) so it cannot time out.
- `web.bat` starts the daemon (if needed) and opens the dashboard; a scheduler-tick watchdog dumps all thread stacks if a tick stalls.
- **`tq drain on|off|status`** (config `admission_drain`): finish what runs, start nothing new, also for remote workers; the web UI shows a **Drain mode** banner. **`tq stop-daemon --keep-runs`** leaves adoptable runs running. While the daemon shuts down the web UI now shows a **shutting down** banner (tasks handed over to the next daemon, or being stopped) instead of going dark.
- `docs/agents/queue-rules.md`: when to enqueue, how to wait, what not to do.
- **`tq project rename <old> <new>`** (`--dry-run`, `--no-alias`; web: project page **Rename…**; `POST /api/project/rename/<old>`) renames a project id with its history: tasks, runs, usage, limits/colour/freeze settings, scoped tokens and workers, `depends_on` references in other projects, the `projects.yaml` key, the log folder and the archive file move in one step, with backups and an undo (rename back). The old name stays an alias (`tq project alias list|rm`) so old YAMLs, CLI keys, MCP and API calls keep working. Admin only; refused while a task of the project runs. Schema 37 (`project_aliases`).

### Audit round 4 (2026-11-25)

- **Port safety.** The daemon binds its port exclusively (on Windows a stray `python -m http.server 8765` used to share it and half the API calls got a 404). Every response carries `X-TQ-Service`; the CLI and MCP report "port answered but is not tqdaemon (pid ...)" instead of "did not answer" and never fall back to SQLite for it; `tq doctor` and a watchdog (`platform.port_conflict` message) detect a second listener. `tq port [--free]`; `web.bat` follows the configured port.
- **Security.** DNS-rebinding guard (`allowed_hosts`): without an `auth_token` the API refuses non-local `Host` names; `auth_token` cannot be cleared while bound to the network; the standby server refuses cross-site and rebound requests; read tokens can no longer fetch bundles, sync files, run data or the token list; webhook URLs are redacted in the config audit; YAML saves are ownership-gated and audited; a 10 s budget for headers before auth; `tq doctor` warns on a LAN bind.
- **Correctness.** YAML edits made while a task runs are applied afterwards; database errors during sync are retried instead of marking a file invalid; relocate keeps statuses in one transaction, restores `projects.yaml` on failure, uses a WAL-safe backup and never re-queues finished tasks; rename moves message history and re-checks for running tasks under the write lock; `tq add` offline lands the YAML in the queue folder; submit is atomic and honours the queue cap; preflight failures and block reasons no longer overwrite a task that was claimed meanwhile; remote leases are held for a grace period after a host sleep; message dedupe is race-free and retention is per project.
- **API / CLI / MCP.** Bounded `limit` parameters, JSON 500s instead of dropped sockets, `hold` rejects `inf`/`nan`, renamed projects resolve on every task route, log streams resume (`?last_id=`), a consistent write-token scope table, project-scoped tokens may read their own messages; MCP `validate_queue`, bounded `my_tasks`, `ack_message` through the master; `tq validate --deep|--json|--project`; `tq messages ack --all`; usage errors exit 2.
- **Speed / memory.** Files are streamed, one status snapshot is computed per expiry, dependency checks are batched, `usage_snapshot` is pruned, the WAL is size-limited and checkpointed hourly, the config view is read-only.
- **Web UI.** Live Messages badge, Acknowledge-all, `aria-current` on the active tab, one log-stream cap across views, notification polls coalesced; `npm run typecheck` is clean.
- **Tokens.** Optional expiry (`expires_in_days`, enforced on every request), rotation (`POST /api/tokens/<id>/rotate`, Rotate button), and a `feed` scope that can read only the Atom message feed (usable as `?tq_token=` without the deprecation warning). The Tokens tab shows the expiry.
- **SSE health.** `/api/status` and `/api/health` report open event/log streams against the cap (`sse`), and the UI shows a banner when every slot is taken. One toast per finished run when both `toast_notifications` and a `toast` channel are on.
- **Dev process.** `scripts/ratchets.json` (mypy 44 files, complexity waivers, imports, inline JSON parsing), process-cache registry reset per test, CLI import budget, nightly audits fail on findings, one pre-commit gate that runs the tests importing the staged modules, `check_docs` compares CLI subcommands.

### Security

- A write-scoped API token can no longer relocate or release a project (admin only). A non-ASCII token header is a clean 401 instead of a server error.
- Worker auto-upgrade only installs a wheel the master signed (HMAC with the shared token) and only from a plain path on the master; `tq export` blanks the stored `auth_token` unless `--with-token`.
- API tokens in the query string log a one-time deprecation warning. Ruff security rules (S104/S105/S202/S324/S606/S608/S310/S603/S607) are enforced.

### Changed

- GPU-looking keys under `resources:` (`gpu`, `vram`, ...) are rejected instead of silently ignored; other unknown keys warn.
- A running task's declared VRAM is held as `max(live, declared)`, not live + declared (Windows hides per-process VRAM), so two declared-5 GiB tasks no longer share a 6 GiB card.
- Schema version 36 (new `gpu_leases` table).

### Fixed

- `tq archive` no longer archives a finished task that an unfinished task depends on (the dependent would be blocked forever as "not found"); output reports `kept_as_dependency`.
- `tq archive` / archive age now uses `finished_at`; `updated_at` is rewritten by every sync, so `--older-than` matched nothing.
- Scheduler tick could take minutes: YAML cache cleanup resolved every cached path once per project.
- Docs page: "Could not load this guide" for every guide when the sidebar had grouped guides.
- `tq retry --force` is parsed (the ownership hint told you to pass it, but it was treated as a task id).
- `tq remove` no longer reports "currently running" when the task was already gone.
- A task's own last RAM peak can no longer block it for hours when it declares `ram_gib`.

### Added (earlier, unreleased)

- **Timeline** lists queued tasks that get no bar, with the reason (paused/frozen project, dead dependency, unmet dependency, after the window); `GET /api/timeline` returns `not_shown`.
- **Archive… button** on the project page: preview how many finished tasks older than N days (chosen statuses) would go, then archive them (same as `tq archive`: JSONL export, YAML moved to `archive/`, rows dropped).
- **Settings dialog** replaces "Resource limits": tabs (Limits, Scheduling, Memory & safety, Stopping & restart, Notifications, Server, Retention, All settings), every change staged with an unsaved-changes count and applied by one Save. Every config key now has a UI (the "All settings" tab is generated from the server's key list, `GET /api/config/schema`).
- **One limits tree** (Settings → Limits, `tq limits`, `GET /api/limits/tree`, `POST /api/limits/node`): all > sets > projects, the same caps on every node, each the total of what runs under it; the form shows the effective ancestor cap and live usage, and can create, delete and re-parent sets. Project page has a **⚖ Limits…** shortcut — per-project max tasks is now one click away.
- **Hard stop**: `tq stop <task> --now`, drawer **Kill now**, project "Kill all now", `?hard=1` on the stop API, MCP `stop_task hard=true` — kills the process tree immediately instead of waiting for a checkpoint (`tq.stop.killed`); works on remote workers too.

- **Start now** (task drawer button, `tq start-now <project/task_id>`, `POST /api/start-now/<project>/<task>`): a task you start by hand goes first in line and ignores RAM/VRAM the scheduler is holding for other waiting tasks. Unlike Force it never overcommits: it still needs real free memory and respects dependencies, locks and limits.

## [0.9.0] - 2026-11-12

### Changed

- **Project set limits are subtree totals.** `bots: max_tasks=4` now means at most 4 running tasks across every project under `bots/` (also CPU, RAM, VRAM and GPU-hours/day). Previously each member inherited the value as its own cap. Only `min_tasks` is still inherited per project. The root ("all") is the global config. Over-cap sets have their newest local runs stopped, as with per-project caps.
- `tq set rename` moves the set's limits (and those of its descendants) along with the projects.

### Added

- **GPU memory by program** (Resources → hardware): every process holding VRAM per GPU — tqdaemon tasks marked, other programs highlighted, unattributed memory shown — with a hint to close them. On Windows, where the driver reports no per-process memory, the values come from the "GPU Process Memory" performance counters (the Task Manager source).
- **GPU first** (`gpu_first`, default on): equal-priority GPU tasks start before CPU tasks while the GPU is idle.
- Queue page: project chips are coloured by the project's worst live state (red failed, orange interrupted, blue running, yellow waiting, green completed); group and tag chips are hidden while "all" projects are shown.
- Header project picker lists the set tree (all > bots > demo …); set chips show running/cap; Config → project sets can add and remove tree nodes.
- Explicit set nodes: `tq set node add|rm <path>` and `POST /api/project-sets/node`, so a node (e.g. `bots`) can exist and carry limits before any project is assigned. `GET /api/project-sets` returns per-node `limits`, `running` and `explicit`.

### Removed

- The transitional `taskqueue` import shim (private checkout only). Use `tqdaemon`.

### Fixed

- Stopping a task on Windows no longer sends Ctrl+C to every process on the daemon's console (it could interrupt a foreground `tq` or test run); a graceful Ctrl+Break now goes only to a child that leads its own process group.
- Daemon shutdown no longer marks a task it killed as completed (a task trapping SIGTERM and exiting 0 used to release its dependents).
- An older tqdaemon refuses to open a database with a newer schema instead of deleting the settings it does not know.
- `/api/yield-master` now actually hands the lease to a standby; HTTP-triggered relocate/sync no longer share the scheduler's DB connection; the project registry is never briefly empty during reloads.
- Log streaming no longer re-sends lines when the log grows during a read, and recovers after truncation.
- Admission tolerates `null` resource fields; remote wall-clock caps use monotonic time; project limit changes apply immediately.

## [0.8.0] - 2026-11-11

### Changed

- **Renamed the project from `taskqueue` to `tqdaemon`** (PyPI distribution `tqdaemon`; `taskqueue`, `tq` and `task-queue` were taken). The `tq` command is unchanged; the Python package is now `tqdaemon`.
- New names: `TQDAEMON_HOME` (env), `~/.tqdaemon` (state home), `.tqdaemon/project.yaml` (per-project config), MCP server name `tqdaemon`.
- Migration: the old env var `TASKQUEUE_HOME`, an existing `~/.taskqueue` home, `.taskqueue/project.yaml` and runs started under the old wrapper module are still recognised. To migrate by hand: stop the daemon, rename `~/.taskqueue` to `~/.tqdaemon`, reinstall (`pip install -U tqdaemon`), `tq start`.

### Added

- Automated demo GIF (`scripts/record_demo.py`), issue/PR templates and Dependabot config; PyPI publishing wired into the house publish flow.

## [0.7.6] - 2026-11-08

### Added

- Slim stranger-facing README (EN/PL/ZH/AR) with hero image, agent CTA, and transparency note (no product phone-home).
- Marketing GitHub Pages tree under `site/` (landing, sitemap, robots); CLI encyclopedia moved to `docs/operators/cli.md`.
- Root `llms.txt` and expanded package keywords for discoverability.

### Fixed

- Deep-audit reliability work for remote `stopped` claim paths, MCP mutate helpers, scheduler admit hot path, and web UI SSE/log races (F-244–F-258).

## [0.7.5] - 2026-11-01

### Added

- Queue hygiene report: `tq hygiene` / `tq report --hygiene`, MCP `report` with `kind=hygiene`, and `GET /api/hygiene` — churn rates, multi-use vs flaky classification, and honest archive proposals (`agent_prompt`; never auto-archives).
- `tq archive --max-completed-runs N` so archive proposals can skip multi-use tasks (hygiene uses `1`).
- Tasks keep `completed_run_count` / `total_run_count` (schema 33); `tq list` reads them instead of scanning all runs.
- History tab pages with a fixed offset (Prev/Next) and mounts log/history expand rows only when opened.
- Help topic `queue-hygiene` and operator/docs notes distinguishing hygiene from retention prune and agent usage summaries.
- House `publish.manifest.yaml` and dual-tree export readiness for the public GitHub mirror.

### Changed

- Unscoped queue `sort=deps` / `sort=order` require a project filter when more than 2000 tasks match.
- `/api/deps` applies project, suite, and `project/task_id` focus in SQL before building the graph; unscoped graphs cap the SELECT at 500 nodes.
- `GET /api/tasks/<project>/<task_id>/runs` is paginated (`limit` default 50, max 200; `offset`).
- Unscoped `GET /api/task-stats` returns at most 500 tasks (prefer `project=`).
- History anomaly badges are computed in a batched pass per page instead of one query per completed run.

## [0.7.4] - 2026-10-26

### Added

- Initial public changelog baseline matching `pyproject.toml` version 0.7.4.
