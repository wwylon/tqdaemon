# How the scheduler works

Reference for the local admission-control path: how the daemon decides what to
start, what to stop, and how it estimates what a task will cost.

Field reference for what a YAML may declare: [`task_standards.md`](task_standards.md).

**Master–worker:** local admission (this doc) and remote worker claims share `filter_task()` in `tqdaemon/scheduler.py`. Remote workers pull via `GET /api/worker/next-task`. With `placement_mode=binpack` (default), claim is gated by best-fit among online peers (see §3 Remote scoring). Full reference: [master_worker.md](master_worker.md).

---

## 1. The tick loop

The master runs two scheduling paths:

### Full tick (every `scheduler_interval_sec`, default 5s)

Actual order in `daemon_tick` (doc aligned to code, Round 11):

1. **Lease / clock** — renew or reclaim master lease; clock-jump recovery.
2. **Sync** — YAML reconcile (`_sync_project`).
3. **Sample** — refresh host CPU/RAM, and per-run RSS for every active run (fast `psutil`; no `nvidia-smi` on this path).
4. **Hung / stops / reap** — hung-remote checks, stop requests and wall-clock caps, detect finished local subprocesses, finalize DB state.
5. **Heartbeat** (every `heartbeat_sec`) — VRAM probe + peak updates when due.
6. **Hard-RAM / VRAM relief** — if host RAM or device VRAM is above hard limits, stop tasks until the projection falls under the soft limit (§4).
7. **Evict** — drop runs that no longer fit a lowered limit or an exceeded `max_concurrent_tasks`. The runs
   cheapest to stop above a lowered global / project / set limit get a cooperative suspend (same cost as the
   RAM stop: progress, priority, work lost since the last checkpoint, restartability, time left; newest run on ties); they end `stopped` /
   `tq.stop.limit` (not `interrupted`) and restart, with `resume_args`, when there is room again.
8. **Cancel deps / scavenger / Admit** — cancel dead/negative dependents, preempt scavengers, then start queued tasks that fit (§3). Dependency peers must all be `completed` (`filter_deps`); resume from checkpoint uses the same gate.

Admission is skipped entirely while a recovery cooldown is active (§4).

**Running tasks and deps:** each tick re-checks `depends_on` for every `running` task. If an upstream was re-queued (or otherwise left `completed`) while a dependent was still executing, the dependent is cooperatively stopped with `tq.stop.deps` → status `stopped` (auto-restartable). The next admit waits until peers complete again, then may use `resume_args`.

Between full ticks the daemon sleeps up to `scheduler_interval_sec`, but **wakes immediately** when a local subprocess exits (§1.1), and also when work is **enqueued** via `tq retry` / force / YAML sync (`wake_scheduler` in `sched_wake.py`). On an early wake, if a sync is pending (`_sync_requested`), the daemon runs sync before admit so newly written YAMLs are visible in the same pass.

### Fast path (on local subprocess exit)

When any local `ActiveRun` finishes, the reader thread signals `sched_wake` (`tqdaemon/sched_wake.py`). If the daemon is sleeping between ticks, it runs a **minimal pass** instead of waiting for the next full tick:

1. **Reap** — same logic as step 2 above.
2. **Admit** — same gates as the full tick (`recovery_cooldown`, CPU soft gate, `ResourceBudget`, `admit_max_per_tick`, …). Optionally sync first when `_sync_requested`.

It does **not** re-run heartbeat or pressure relief on every wake. Safety gates inside `_local_admit_queued` still apply; `force_run` and recovery cooldown behaviour are unchanged.

Typical handoff when resource gates pass: **under ~1s** from process exit to `>> started` for the next queued task. The full tick interval is only the fallback when nothing is finishing during the sleep window.

### 1.1 Finalize and handoff diagnostics

On exit the local runner:

- Flushes cached progress/peaks to the DB (**without** a finalize-time `nvidia-smi` probe).
- Atomically updates `runs` + `tasks` in one transaction (`finalize_run_and_task`).
- Runs `on_complete` / `on_fail` / `rearm_on` hooks synchronously (re-queue dependents).
- Runs `teardown` in a **background thread** so a slow shell hook cannot stall admission.
- Fires opt-in `notify_url` webhooks asynchronously (unchanged).

**Measure handoff in logs:**

```powershell
tq log --grep ">> started|-> completed|admission frozen|admission skipped"
```

| Log pattern | Likely cause |
|---|---|
| Gap ≈ `scheduler_interval_sec` only on an **old** daemon | Upgrade/restart — fast path missing |
| `admission frozen for Ns after resource-pressure stop` | `recovery_cooldown_sec` after RAM/VRAM kill (intentional) |
| `RAM: prior peak/hint … would exceed hard limit` | Anti-flap; OS has not reclaimed RSS yet |
| `hold … reserved for proj/task` | P6 headroom reservation for top blocked task |
| Long gap with no block lines, task has `teardown:` | Pre-async-teardown daemon, or teardown still running while **next** task waits on RAM |

Optional tighter fallback poll (in addition to fast path):

```powershell
tq config set scheduler_interval_sec=2
```

Min is `1`. Do not set `recovery_cooldown_sec=0` unless you accept admitting into unreclaimed RAM after a pressure stop.

```mermaid
flowchart TD
  sample[Sample host and per-run RSS VRAM]
  hb[Heartbeat peaks]
  hard{Above ram_hard_limit_pct?}
  stop[Stop victims]
  evict[Evict over limits]
  cooldown{Recovery cooldown?}
  admit[Admit queued that fit]
  sample --> hb --> hard
  hard -->|yes| stop --> evict
  hard -->|no| evict
  evict --> cooldown
  cooldown -->|yes| skipAdmit[Skip admit]
  cooldown -->|no| admit
```

## 2. Estimating what a task will cost

Declared `resources:` are a *hint*, not the truth — the common failure is a task
that declares nothing, or declares far less than it uses. `tqdaemon/estimate.py`
resolves an estimate for every candidate, taking the **maximum** of the declared
value and the predicted one, floored at `default_task_ram_gib`.

Prediction walks the first source that has data:

| Source | Basis |
|---|---|
| `history` | p95 of `peak_ram_gib` / `peak_vram_gib` over the task's own last `resource_predict_runs` runs (default 5) |
| `sibling` | runs of other tasks sharing the same `yaml_source` |
| `group` | runs of other tasks sharing the same `grp` |
| `default` | `default_task_ram_gib` floor; VRAM 0 |

**Why `sibling` matters.** A `matrix:` block expands one YAML into N tasks
(`job_seed0` … `job_seed4`) that all share a `yaml_source`. They are the same
program with a different flag, so once `job_seed0` has run, its measured peak is
the best available estimate for every sibling — without this they would all be
zero-history guesses admitted together, which is exactly the shape of the
incident that produced this design.

An estimate resolving to `default` with no declared VRAM is flagged **unknown**
— the scheduler genuinely does not know what this task will do (§3).

## 3. Admission

Queued tasks are ranked (`sort_queued_fairshare` in `resources.py`), then the
same **Filter → Score → Reserve → Assign** path in `tqdaemon/scheduler.py`
runs against a `Node`: `master-local` for the daemon, or a worker row for
`claim_next_remote_task`. Hard filters (project, OS/arch/tags, RAM, per-GPU
VRAM, deps, exclusive / exclusive_project, freeze/pause, global/project limits) are shared.
The local tick still uses `ResourceBudget` (live host RAM, estimates, antiflap)
after those filters pass. Remote leftover RAM comes from running-on-this-worker
reservations plus heartbeat `load` (R-008). Claim path also uses
`estimate_task_resources` (same sources as local).

**GPU first (`gpu_first`, default on).** While no GPU task is running, tasks that declare
`gpu_vram_gib > 0` sort before CPU-only tasks **whatever their priority**; priority and aging still
order each of the two groups. Once a GPU task runs, plain priority order returns. Concurrency limits
still apply, scavenger tasks still go last, and a CPU dependency of a GPU task gets no precedence.
A GPU task waiting on a dependency or in a paused project does not hold CPU tasks back. A runnable GPU
task that does not fit yet (for example VRAM taken by a GPU lease or another process) is the top task:
the RAM/VRAM reservation can hold capacity for it, and if it is `exclusive`, admission drains for it,
even when CPU tasks have higher priority. The host CPU gate (`cpu_limit_pct`) and pressure cooldowns can still delay every
admission, GPU tasks included. Exception: an `exclusive` (or `exclusive_project`) task that is first by priority stays ahead of
GPU tasks, otherwise each GPU task that ends would let the next one in before it. `tq config set gpu_first=0` turns it off.

**Automatic ordering.** Within each GPU-first group the queue is ordered by an effective priority: the task's
own `priority`, plus an age bonus (+1 per 5 minutes waiting, at most +20), plus automatic adjustments that
projects cannot make because they do not see each other's queues (`sched_score.py`). Each is bounded by its
weight in priority points; set a weight to 0 to turn the factor off (all 0 gives plain priority order):

| Key (default) | Adjustment |
|---|---|
| `sched_w_nearly_done` (10) | A task resumed after a stop gets `w x` the progress fraction of its last run, so nearly finished work completes first. |
| `sched_w_short` (10) | `w / (1 + T / sched_short_ref_sec)` for the estimated time to finish `T`: the remaining time of a resumed run (progress rate, else history), or the median of past completed runs. No estimate counts as `T = sched_short_ref_sec` (1800 s), half the bonus. |
| `sched_w_spread` (5) | `-w` per running task of the same project (at most 2), so one project does not take every slot. |
| `sched_w_cpu_share` (5) | `-w x` the project's share of recent CPU seconds across all projects (decayed with `fairshare_halflife_days`). |

A close priority gap is reordered; a gap larger than the sum of the weights is not. `tq why` and `tq plan`
show the breakdown (`queue order: priority 50 +short 6 -spread 5`). The candidate window is still picked by
plain priority (§ candidate window), so the adjustments reorder tasks inside it. GPU fair share
(`fairshare_weight`) is applied after all of this, as a tie-break.
Because the adjustments are fractional, tasks with the same priority no longer start strictly in submission
order; tasks that must run in sequence need `depends_on`.

**GPU leases (`tq lease`, `tq gpu run`).** Interactive GPU work (a pytest GPU tier, a demo) can ask the scheduler for VRAM instead of racing it: `tq gpu run --vram 3 -- python demo.py` waits until the VRAM is free, runs the command and releases the lease. Active leases are held like a running task's declared `gpu_vram_gib` (`max(live host VRAM, declared tasks + leases)`, never the sum), waiting leases are granted in priority then FIFO order before queued tasks, and a lease ends on release, TTL (default 900 s) or when its holder process dies. They appear in `tq capacity`.

**Ollama unload (`ollama_unload_url`, default off).** Set it to an Ollama base URL and a GPU task that is blocked on VRAM (and does not itself use Ollama) makes the daemon ask every resident model there to unload (`keep_alive: 0`), at most once a minute. Remote URLs need `notify_allow_remote=1`.

**Exclusive drain.** When the top runnable task is `exclusive` (or `exclusive_project`)
and others are still running, no other task (of that project, for `exclusive_project`) is
admitted until it has started. Without the drain, a steady supply of small tasks would keep
the host busy forever and the exclusive task would starve. Blocked tasks show
`draining for exclusive task <key>`; `force_run` bypasses it.

**Candidate window.** Both paths look at the top `admit_candidate_window` (default 256)
queued rows by priority. When that window is full, up to the same number of *further*
rows are appended if their dependencies are met and their project is not frozen or paused,
so a block of blocked high-priority tasks cannot hide runnable lower-priority ones.

### Remote scoring (PC-1)

After a worker passes `filter_task` for candidate T, `score_assignment` compares
leftover RAM (and VRAM when needed) against other **fresh online** eligible
workers. If another peer scores strictly better, the claim is skipped unless
the task is aged (`placement_age_sec`) or `placement_mode=first_fit`.
See [master_worker.md](master_worker.md) “Many workers”.

```mermaid
flowchart TD
  filt[filter_task accepts T on W]
  mode{placement_mode binpack?}
  peers[Build Nodes for fresh online peers]
  score[score_assignment leftover RAM plus VRAM]
  better{Peer scores strictly better?}
  aged{Wait beyond placement_age_sec?}
  claim[Allow claim]
  skip[Skip T]
  filt --> mode
  mode -->|first_fit| claim
  mode -->|binpack| peers --> score --> better
  better -->|no| claim
  better -->|yes| aged
  aged -->|yes| claim
  aged -->|no| skip
```

### Remote P6 hold (PC-2)

If the top fairshare queued task fits no worker’s free capacity but fits some
worker’s total, its estimate is held on the roomiest worker so small tasks
cannot drain that headroom (`reservation_max_ticks` × `scheduler_interval_sec`).
Does not set YAML `exclusive`. Full Slurm-style backfill remains a later gap (§7).

```mermaid
flowchart LR
  top[Top queued task]
  free{Fits free on any node?}
  total{Fits total on some node?}
  hold[Reserve estimate on roomiest]
  pack[Small tasks may pack]
  top --> free
  free -->|yes| pack
  free -->|no| total
  total -->|yes| hold
  total -->|no| pack
```

For each queued candidate, in queue order (GPU first, then effective priority as above):

- **Estimate** resources as above.
- **Unknown cap** — if `max_concurrent_unknown` (default 1) tasks with unknown
  cost (no RAM/VRAM declaration and no history/sibling/group signal) are already
  running, no further unknown task is admitted. The first zero-history undeclared
  task runs alone and *produces* the history its siblings inherit. A declared
  `ram_gib` below `default_task_ram_gib` still counts as known — the floor may
  raise the numeric estimate without consuming this slot.
- **Fit** — `ResourceBudget.fits()` checks the estimate against CPU, per-device
  VRAM, and host RAM. The inventory comes from NVML, or `nvidia-smi` when NVML cannot load, on a separate thread (`sample_off_tick`), so
  a slow probe never holds the tick. A failed probe does **not** become “this machine
  has 0 GiB VRAM”: the daemon keeps the last successful GPU inventory (and a
  short grace if the tool briefly reports zero devices). Admission then says
  `GPU: probe failed: …` instead of `limit is 0.0`.
- **Reserve and start**, then stop after `admit_max_per_tick` (default 1)
  admissions this tick. `admit_settle_sec` optionally sleeps and re-samples
  between admissions.

### Preemptible tasks (`preemptible: true`)

A long run that declares `preemptible: true` (with `resume_args`) may be paused for more important work. A queued
task C could pause a running task V when C's priority is at least V's `preempt_min_priority_gap` (default 10) higher,
C waits only on capacity (`tq.block.resources`; for a project cap, V must be in the same project), V's exit would
make room for C (a slot cap: any run; a CPU / RAM / VRAM block: V holds at least C's declared amount of each resource
the block names), V has run `preempt_min_runtime_sec` (default 10 min), was paused fewer than `preempt_max_per_day`
(default 3) times since local midnight, is local and not `exclusive`. The cheapest victim goes first: lowest
priority, then the most recent checkpoint, then the shortest run.

**Off by default (`preempt_enabled=0`).** The daemon then only logs, about once a minute and once per pair,
`would preempt (dry run): C … could pause V …` to `daemon.log`, and `tq why C` shows it. Watch that log for a few
days, then `tq config set preempt_enabled=1`.

**Switched on.** At most one pause per `preempt_cooldown_sec` (default 60), and none while an earlier victim is still
stopping. V gets the cooperative suspend scavengers get (control file → `suspend_grace_sec` → SIGTERM), ends
`stopped` / `tq.stop.preempt`, and restarts with `resume_args` once there is room. Its project gets
`task.preempted` (who paused it, how old its last checkpoint was).

**`preempt_mode: at_checkpoint`.** The control file also carries `mode: at_checkpoint` and a `deadline`; the task
finishes its current unit, saves (`tq_client.on_suspend`) and exits 75. The forced stop waits
`preempt_checkpoint_wait_sec` (default 900) instead of `suspend_grace_sec`. Older clients see a plain `suspend`.

**Guard rail.** A task whose pauses ended twice within 7 days without exit 75 (it ignored the request or crashed)
is no longer picked; its project already got `advice.not_restartable`. The web UI marks preemptible tasks with a
`preemptible` chip; a paused run shows `stopped` with "Paused for a higher-priority task". Design:
[`plan/priority_preemption.md`](../plan/priority_preemption.md).

### Scavenger tasks (`class: scavenger`)

Filler work (extra seeds, wider arms) that must never delay real work.

- **Admission:** scavengers are judged *after* all normal candidates in a tick.
  If any non-scavenger task was refused for capacity (`tq.block.resources`: global
  or per-project caps, CPU/RAM/VRAM) this tick, scavengers wait with
  `tq.block.scavenger`. Blocks on deps, pause, freeze or services are not
  contention. `force_run` bypasses.
- **Preemption:** each tick, if a scavenger is running and a non-scavenger task is
  queued with a recorded `tq.block.resources` (excluding `project …` own-cap
  blocks), one scavenger is cooperatively suspended (control file →
  `suspend_grace_sec` → SIGTERM). At most one per `scavenger_preempt_cooldown_sec`
  (default 60) and none while a previous victim is still stopping.
- **Resume:** the run ends `stopped` / `tq.stop.scavenger` (exit 75 is *not*
  recorded as `suspended`) and is re-queued automatically, using `resume_args`.
- **v1 limits:** local daemon only — remote workers do not apply the class gate
  or preempt.

### Per-project minimum slots (`min_tasks`)

With a global `max_running_tasks`, a project may set `min_tasks` (Config page / `/api/project-limits`). While that project has queued work and fewer than `min_tasks` running, *other* projects' tasks are refused once `running + unmet minimums >= max_running_tasks` (`block_reason`: "slots reserved for other projects' min_tasks"). An idle project reserves nothing; `force_run` bypasses; the timeline forecast ignores minimums.

### Per-operator / agent quotas (`started_by`)

Global caps (Settings / `tq config set`) limit how much one operator or agent can hold when tasks carry `started_by` (`TQ_OPERATOR`, MCP claim, etc.). Empty `started_by` is uncapped. Zero means off.

| Key | Effect |
|---|---|
| `operator_max_running` | Concurrent running tasks for that operator. |
| `operator_max_gpu_hours_day` | Sum of `usage_snapshot.gpu_seconds` today (UTC) for GPU tasks. |
| `operator_max_failed_day` | Failed runs today (UTC) attributed to that operator's tasks. |
| `operator_max_wall_hours_day` | Sum of run wall-clock today (UTC), including live running elapsed. |

Blocked tasks get `tq.block.operator_quota`. Raise the cap, wait for slots/budget, or clear ownership.

### Project-set totals

A limit on a project set (`tq set limits bots max_tasks=4`, Config → project sets) is a **total for the
whole subtree**: at most 4 running tasks across every project under `bots/`, and likewise for
`max_cpu_cores`, `max_ram_gib`, `max_gpu_vram_gib` and `max_gpu_hours_day`. Every ancestor is checked, so a
child set can be tighter than its parent. The root ("all") is the global config. Lowering a set total
below what runs stops the cheapest-to-stop local runs of that set. Only `min_tasks` is inherited per project.
Blocked tasks show `set <path> <field>=<cap> reached`.

### One limits tree

All caps live in one tree — `all` (global config) > sets > projects — with the same fields on every
node (`max_tasks`, `max_cpu_cores`, `max_ram_gib`, `max_gpu_vram_gib`, `max_gpu_hours_day`). A cap is the
total of everything running under its node; an empty value means no cap of its own, and the tightest
ancestor still applies. `tq limits` prints the tree (own value, or `≤N (node)` for the effective
ancestor cap, plus running count); `tq limits <node> field=value` sets one (`all`, a set path, a project,
or `set:`/`project:` to disambiguate; empty value clears). The web UI edits the same tree in
Settings → Limits (project page: **⚖ Limits…**). API: `GET /api/limits/tree`, `POST /api/limits/node`
`{kind: root|set|project, path, fields}`. Storage is unchanged (global keys, `set_limit_*`,
`project_limit_*`). Task groups, tags and suites are labels inside a project and carry no limits.

### Steering a project

`tq steer` and the Steering page set a level per project (table `project_steer`):

- **first** and **idle** are ranks before and after every other project, ahead of all points and of "GPU tasks first".
- **boost** and **throttle** add +30 / -30 points to the score; throttle also allows one task at a time.
- **hold** is the freeze flag, with an optional end.
- "Tasks at once" with first or boost replaces the project's own `max_tasks` for new starts. Computer, set, CPU, RAM and VRAM limits are unchanged.

Levels apply to local starts, remote claims, `tq plan` and the Timeline alike. A level never stops a running task: when a boost ends with more tasks running than the project's own limit, they finish and nothing new starts until the project is under its limit. There is no MCP tool for levels, so that agents do not raise their own project; every change is in the audit log with who made it.

### Run window and thermal guard

A task with `run_window` is admitted only inside its local-time windows (`tq.block.window`, with the time until
the next opening). With `gpu_temp_max_c` set (Settings → Scheduling; 0 = off), tasks that declare
`gpu_vram_gib` wait with `tq.block.thermal` while the hottest GPU of the node is at or above the limit, and start
again once it is 3 °C below it, so admission does not flap around the limit. CPU tasks are not held. Neither rule
stops a task that is already running. Projects with held GPU tasks get a `project.gpu_hot` message, at most once
an hour.

### Hard stop

`tq stop <task>` is cooperative: a control file asks the task to checkpoint, and the tree is killed only
after `graceful_stop_sec`. `tq stop <task> --now` (UI **Kill now**, `POST /api/stop/<p>/<t>?hard=1`,
MCP `stop_task hard=true`, `tq stop --project P --now`) sets `stop_requested = 2`: the next tick kills the
process tree with no grace — also upgrading a cooperative stop that is still waiting — and the run ends
**interrupted** with `tq.stop.killed`. Remote workers get the run in `kill_run_ids` and kill it at once.

### VRAM admission: declared vs live

Declared `resources.gpu_vram_gib` is **not** summed against physical VRAM for
tasks that are already running:

- **Running local tasks** are charged at *live measured* device usage
  (`ResourceBudget` seeds `gpu_reserved` from `gpu_live`).
- **The candidate** is charged its *estimate* (declared, or the larger history
  p95; see the estimate table above). It is admitted iff
  `live + estimate <= gpu_limit` **and** some single device has `estimate` free.
  Same-tick admissions add their estimate on top.
- So declared VRAM may exceed physical VRAM when real use is low: three running
  tasks that declare 4.0 GiB but use ~0.4 GiB each leave room for a 0.5 GiB task,
  and a 4.0 GiB candidate is refused once live use leaves less than 4.0 GiB.
- `tq capacity` → `vram_gib_reserved` is only the *informational* sum of declared
  values over running local tasks. It can exceed `vram_gib_total` and does not
  gate admission; `vram_gib_free` (limit minus live/reserved) is what admission
  uses.
- A candidate whose estimate exceeds total VRAM never runs on this machine
  (`tq.block.vram_exceeds_system`). Remote workers use `max(live, declared)`
  per worker when computing free capacity.
- Declare measured values: under-declaring a task that later spikes is caught
  only by the hard VRAM stop (`vram_hard_limit_pct`, see Limitations).

### The RAM gate is additive

`ram_reserved` is seeded each tick from live whole-host used RAM, then topped up
by same-tick reservations. The gate is:

```
ram_reserved + estimate > ram_limit   ->  refuse
```

It asks *"will this task put the host over?"*, not *"is the host already
over?"*. The latter always overshoots by at least one task, since nothing is
over-limit until after the task that pushed it there has started.

### Unsettled reservation

A task that has been running for less than `settle_window_sec` (default 180s)
has not yet reached its peak — it may still be loading model weights. For those,
the scheduler reserves `estimate − current_rss` on top of the live host reading,
so memory that is about to be consumed is not treated as free.

The live host sample already includes the task's current usage, so only the
*difference* is added; adding the full estimate would double-count it.

### Fail closed

If host RAM cannot be read at all, `ResourceBudget` records
`measurement_failed` and `fits()` refuses everything. Admitting blind is how a
host gets wedged.

### Shadow mode

`tq config set admission_shadow_mode=1` **logs** resource-fit decisions that
*would* block (`SHADOW would-block` in `{home}/daemon.log` via
`tq log --grep SHADOW`) but **still admits** those tasks — soak mode for
validating a new gate against a live queue before you rely on enforcement.
It is not “observe and refuse.” Diff the log against what actually ran for
one night, then turn the mode off so `fits()` blocks again.

`tq force <project/task_id>` bypasses the gates; the daemon logs a WARN naming
the gate that was overridden.

`tq start-now <project/task_id>` (UI drawer **Start now**) is the safe operator
start: the task goes first in line (before the candidate window cut) and RAM/VRAM
*held* for other tasks — the P6 top-task reservation and same-tick admissions —
does not count against it. It still needs real headroom (live usage + its
estimate under the soft limit) and respects dependencies, locks, anti-flap and
project/set/global caps. Stored as `force_run = 2`; cleared when the task starts.

## 4. Stopping under pressure

Above `ram_hard_limit_pct` the daemon stops tasks in a loop until the projected
host usage falls under the soft limit, capped at `stop_max_per_tick` (default 2)
per tick so one spike does not clear the whole queue. Each stop reduces the
projection by that task's measured RSS, so it stops as few tasks as will do.

A stop has to help. When a program outside tq holds so much memory that all tasks
together cannot reach the soft limit, tasks are stopped only down to the hard
limit; when even that is out of reach, none is stopped. The daemon log (every
5 min) and the RAM wait reason in `tq why` / `tq list` then name the outside
programs. A task that holds under 10 % of the memory to free is spared while the
other tasks can free enough.

Stops reap the **full process tree** (short grace, then kill) so a `cmd /c`
wrapper cannot leave Python holding RSS after `tq.stop.ram`.

Afterwards admission freezes for `recovery_cooldown_sec` (default 30s). Freed
memory is not returned to the OS instantly; admitting into it immediately is how
a stop cascade starts.

## 4b. Wall-clock cap (not RAM eviction)

When `wall_clock_cap_sec` expires, the daemon (or remote worker) stops the run
with `stop_reason=wall_clock_cap`. Finalize records:

| Outcome | Task status | `last_error_code` | Auto-restart? |
|---------|-------------|-------------------|---------------|
| Cap kill | `interrupted` | `tq.run.cap` | Only if YAML `auto_retry_on_cap: true` and semantics are `checkpointable` / `idempotent` (see [`task_standards.md`](task_standards.md)) |
| Real non-zero exit | `failed` | `tq.run.nonzero` | No (unless you `tq retry` / `max_attempts` policy) |
| RAM hard eviction | `stopped` | `tq.stop.ram` | Yes — `stopped` is admitted like `queued` when soft pressure clears |
| VRAM hard eviction | `stopped` | `tq.stop.vram` | Yes — same auto-restart path as RAM hard stops |

Cap auto-retry immediately sets `status=queued` and increments `cap_auto_retry_count`
(shown in `tq list` as `cap×N/M`). It does **not** use the `stopped` / RAM path.
Manual `tq retry` (including `--project` / multi-ID batch) resets the counter.

### Which task gets stopped

Runs that already carry a `stop_reason` (a stop is in flight) are never re-picked: they
are left out of the candidate list and their current RAM/VRAM counts as relief already
on the way, so a dying victim does not consume the per-tick `stop_max_per_tick` budget.

All three stop paths — hard-RAM relief, limit-drop eviction, and
`max_concurrent_tasks` excess — share `tqdaemon/victim.py`. Each candidate is
scored on the **cost of killing it**, lowest wins:

```
+ 1.5 * progress_pct/100        work destroyed
+ 1.0 * priority/100            operator-declared importance
+ 0.5 * min(1, elapsed/1h)      long uncheckpointed runs are expensive to redo
- 1.0 * restartability          cheap to kill if it can just be re-run
- 2.0 * relief                  how much pressure this actually removes
```

**Restartability** is `1.0` for `idempotent: true`, `0.6` for a task that can
resume (declares `resume_args`, or its last run ended
`interrupted`/`suspended`/`stopped`), `0` otherwise.

Relief carries the largest weight deliberately: a critical host must actually
recover, so a task that frees nothing is never chosen merely for being
restartable. Among candidates that relieve comparable pressure, restartability
and lost work decide — which means a 5 GiB job at 90% with no checkpoint is now
preserved over a 4 GiB idempotent one at 10%, the reverse of the old
biggest-RSS-wins rule.

The runner-up is logged with every stop; without it an operator cannot tell a
good decision from a lucky one.

## 5. Config keys

Every key with its type and one-line meaning: [operators/config-reference.md](operators/config-reference.md) (generated from the schema).

| Key | Default | Meaning |
|---|---|---|
| `scheduler_interval_sec` | `5` | Full tick period and max sleep between ticks. Handoff after local exit is usually much faster via the fast path (§1). |
| `ram_limit_pct` | `80` | Soft gate; admission stops above it. |
| `ram_hard_limit_pct` | `95` | Hard gate; tasks are stopped above it. Must be ≥ soft. |
| `max_concurrent_tasks` | `0` | Legacy: counts every running task (local and remote), like `max_running_tasks`, but `force` bypasses it and it never stops excess runs. Prefer `max_running_tasks`; `tq doctor` flags it. `0` = unlimited. |
| `default_task_ram_gib` | `1.0` | Floor estimate for a task with no history and no declaration. |
| `resource_predict_runs` | `5` | Runs sampled for the p95 prediction. |
| `admit_max_per_tick` | `1` | Admissions per tick — the stagger. |
| `admit_settle_sec` | `0.0` | Sleep + re-sample between admissions. |
| `max_concurrent_unknown` | `1` | Concurrent tasks with unknown cost. |
| `settle_window_sec` | `180` | How long a run is treated as not yet at peak. |
| `stop_max_per_tick` | `2` | Stops per tick under hard pressure. |
| `recovery_cooldown_sec` | `30` | Admission freeze after a pressure stop. |
| `admission_shadow_mode` | `0` | `1` logs would-block resource decisions but still admits (soak). |
| `service_probe_background` | `1` | `requires_services` probes run off the scheduler tick; a first check shows `service probe pending`. `0` probes inline. |
| `adopt_on_restart` | `0` | `1`: new local runs start through a small wrapper so they survive the daemon; `tq restart` (and a daemon crash) leaves them running and the next daemon adopts them. See [Adopting running tasks](#adopting-running-tasks-across-a-restart). |
| `placement_mode` | `binpack` | Remote claim: `binpack` (best-fit among peers) or `first_fit` (legacy). |
| `placement_age_sec` | `120` | Wait before best-fit may be bypassed (0 = always aged). |
| `placement_shadow_mode` | `0` | `1` logs would-skip placement without enforcing. |
| `placement_prefer_last_worker` | `1` | Soft sticky: on equal score, prefer last run’s worker. |
| `reservation_max_ticks` | `60` | Local + remote P6 headroom hold budget (× `scheduler_interval_sec`). |
| `gpu_util_warn_pct` | `15` | Heartbeat WARN threshold: GPU util EMA below this % after settle window triggers a pipeline-bottleneck warning in daemon.log. |
| `ram_settle_sec` | `1800` | How long to wait before RSS trend detection activates (default 30 min). Separate from `settle_window_sec` (GPU settle) because initial ramp-up and multi-stage shard rotations are legitimately large; 30 min gives the OLS window time to average out shard load/free cycles. |
| `ram_leak_warn_gib_per_hour` | `1.0` | Heartbeat WARN threshold: if OLS slope over the 10-min RSS window exceeds this value after `ram_settle_sec`, a memory-growth warning is emitted. Set higher for tasks with known large mmap pre-loads; set to `0` to disable. |
| `clock_jump_threshold_sec` | `0` | Wall-clock gap that counts as sleep/wake (F-001). `0` = auto `max(2×scheduler_interval, 30)`. Raise on laptops if lid-close kills tasks too aggressively. |
| `clock_jump_max_requeue` | `3` | After this many clock-jump interrupts per task in the window, leave the task **interrupted** instead of auto-requeueing. `0` = unlimited (anti-flap disabled). |
| `clock_jump_requeue_window_sec` | `3600` | Rolling window for `clock_jump_max_requeue`. |

The gap is measured from the start of the scheduler's idle wait, so a slow tick (slow probes, a 30 s graceful stop) is never mistaken for a host sleep and does not requeue healthy runs.

A running task that must not be repeated (`at_most_once`, or a written `idempotent: false`) is left running after a wake: sleep only froze it.

**Windows shutdown or sign-out:** no task starts while Windows closes the session. The daemon asks Windows on every admission, listens for the end-session message, and holds the queue for 60 s when Windows refuses to start a program (`0xC0000142` within 15 s). Tasks Windows ended meanwhile land `interrupted`, not `failed`. A run whose end the daemon did not live to record is re-queued at the next start, as after a crash.

When a clock-jump flap triggers, the task gets `tq.infra.clock_jump_flap` — use `tq retry` once the host is stable.

## 6. Memory management — operator guide

### Why everything is blocked even though no tq task is running

`ram_live` is seeded from `ram_used_gib()`: **min(physical used, sum of process
working sets)** when a process walk finishes in time. Physical used is
`psutil.virtual_memory().used` (installed RAM minus available). Available already
includes the standby list, so idle standby pages do **not** inflate the gate.
A process started outside tq (manual training, Jupyter, another project's job)
still counts via its working set — the host has one RAM pool. A large *private
commit* with a small working set (common with CUDA address-space reservation)
does **not** count as used; `tq status` / the stop `block_reason` names the top
holders (working set + private) when a hard RAM stop does fire. Commit charge
is diagnostic only — it is not an admission block.

**Diagnosis — which process is using the memory?**

```powershell
# Windows: list processes >500 MB sorted by working set; also check PrivateMemorySize64
Get-Process | Where-Object WorkingSet64 -gt 500MB |
  Sort-Object WorkingSet64 -Descending |
  Select-Object Name, Id,
    @{N='WS_GB';E={[math]::Round($_.WorkingSet64/1GB,2)}},
    @{N='Priv_GB';E={[math]::Round($_.PrivateMemorySize64/1GB,2)}}

# Then inspect a suspicious PID:
(Get-WmiObject Win32_Process -Filter "ProcessId=<PID>").CommandLine
```

```bash
# Linux / WSL
ps -eo pid,rss,comm --sort=-rss | head -20
cat /proc/<PID>/cmdline | tr '\0' ' '
```

Or run `tq doctor` (prints top consumers with working set and private bytes).

Once you identify the process:
- If it is a **stray tq task** (started by tq but not tracked): find it with `tq list`
  and kill via `tq stop project/task_id`.
- If it is a **manual process** or one started outside tq: kill it directly
  (`Stop-Process -Id <PID>` / `kill <PID>`). tq unblocks on the next scheduler wake (fast path when a tq task exits; otherwise within one `scheduler_interval_sec` tick).

### Preventing stray processes from blocking the queue

1. **Always run long training jobs via tq.** Never start a `>2 min` job manually;
   write a queue YAML instead. If you do start one manually, note the PID so you can
   kill it when the queue needs to run.
2. **Use `teardown` hooks** when a job leaves large dirty/modified pages that keep
   working sets high after exit. Example:
   `teardown: {command: cmd, args: [/c, scripts\py, python, scripts/flush_page_cache.py], best_effort: true}`.
   Teardown runs in a background thread after finalize — it does not block the next task from starting.
3. **Declare `resources.ram_gib` accurately.** Under-declaration hides the true
   cost; the task's measured peak is persisted and used for the next run's estimate.
4. **Declare `resources.gpu_vram_gib` and `exclusive: true`** for GPU tasks so the
   scheduler does not admit a CPU task that would evict the GPU job.

### Windows page-cache after mmap training

Large `np.memmap` reads (e.g. 22 GB training cache) fill the Windows standby list.
`psutil.virtual_memory().available` already treats standby as reclaimable, so those
pages alone do not raise `ram_used_gib()`. Modified (dirty) pages that stay in a
process working set still count until the process exits or the OS writes them out.

### GPU underutilization — pipeline bottleneck

A task can have VRAM allocated (model on GPU) but GPU utilization stuck at 5–20%.
This means the GPU is waiting for the CPU to feed it data. Common causes:

| Cause | Symptom | Fix |
|---|---|---|
| Data not in mmap / pinned format | util spikes then drops to 0 between batches | Use numpy mmap + `pin_memory=True` + `num_workers≥2` |
| `num_workers=0` on Linux CUDA | GPU starves during data loading | Set `num_workers=2` (default for Linux CUDA builds) |
| Small batch size | Short GPU bursts, high CPU-GPU sync overhead | Double batch size; monitor val_mae parity |
| Non-contiguous tensors / Python-loop ops | Consistently low util even with fast data | Profile with `torch.profiler`; look for `.contiguous()` calls or Python loops over tensor dims |
| Inefficient custom kernel (e.g. Mamba2-style scan) | Low util despite correct device placement | Benchmark with `torch.utils.benchmark`; check if a fused CUDA kernel exists |

tq detects this automatically: after the settle window (default 180s), if a task
declares `gpu_vram_gib > 0` and the GPU utilization EMA is below
`gpu_util_warn_pct` (default 15%), a `WARN` appears in `daemon.log`:

```
tq log --grep "WARN.*gpu_util"
```

The threshold can be tuned per machine:
```
tq config set gpu_util_warn_pct=20
```

To flush immediately (requires the worker process to be elevated / run as admin):
```
scripts\py python scripts/flush_page_cache.py   # project-local helper
```
If not elevated, the script exits 0 with an advisory message and standby drains
naturally. Prefer a chunked sequential DataLoader that bounds page-cache growth
at training time when jobs repeatedly leave large standby footprints.

---

## 7. Known gaps

These are real and not yet addressed — do not read the above as full protection:

- **No per-process SM%.** Device GPU util is sampled while a task has attributed
  VRAM; two concurrent GPU tasks show the same device %. Remote live GPU % is
  not on the worker heartbeat (peak sidecar VRAM is recorded at finalize).
- **CPU is gated on declared cores by default.** `cpu_reserved` accumulates *declared*
  `cpu_cores`, so a task declaring 1 core that spawns 32 threads is accounted as 1. Opt in with
  `tq config set cpu_charge_measured 1`: each running local task is then charged
  `max(declared cpu_cores, measured cores)` (its sampled CPU % of the host × logical cores) when
  admitting new tasks. `tq plan` / `tq why` do not yet show the measured number.
- **VRAM hard stop is host-wide, not per-task.** Admission still uses declared
  `gpu_vram_gib`. At runtime, when device used% exceeds `vram_hard_limit_pct`
  (default 95), the daemon stops the highest-VRAM local queue victim as
  `status=stopped` / `tq.stop.vram` (same auto-restart path as RAM hard stops).
  A task that grows past its *estimate* without pushing the device over the
  hard gate is not stopped for that alone; CUDA OOM may still hit another job.
- **Partial reservation / no full backfill.** Local and remote P6 hold headroom
  for a top blocked large task; true Slurm-style backfill with wall-clock
  estimates is still absent (gpt §27 P9).
- **No estimate telemetry.** Predicted-vs-actual is not recorded, so estimator
  drift is invisible.

## Adopting running tasks across a restart

By default a running task cannot outlive the daemon: on Windows it runs in a job object that kills the whole tree when the daemon exits, and on Linux/macOS its output goes through a pipe to the daemon. So `tq restart` refuses while tasks run (unless `--force`, which stops and re-queues them), and a daemon crash loses them.

With `tq config set adopt_on_restart=1`, **new** local runs start through a small wrapper (`python -m tqdaemon.run_wrapper`) instead:

- the task appends its output straight to its log file (on every OS), and nothing kills it when the daemon exits;
- the wrapper waits for the task and writes its exit code to `<log>.exit`, because a restarted daemon cannot read the exit code of a process it did not start.

On startup the daemon adopts every local `running` run whose wrapper is still alive (same pid **and** process create time, so a reused pid is never mistaken for it, and the wrapper on its command line) or whose exit file exists (the task finished during the restart). It tails the log from where it stands, polls the pid, and finalizes the run through the normal path with the recorded exit code, so a task that finished while no daemon was running still lands `completed` / `failed` rather than `interrupted`. Runs without a live wrapper or exit file are reaped and re-queued as before.

`tq restart` now refuses only for running tasks that cannot be adopted (started before the setting was on, or remote); it asks the stopping daemon to leave adoptable runs alive for its successor. `tq stop-daemon` still stops every task. After a crash, adoptable tasks keep running and the next daemon adopts them.

Costs and limits: one small Python wrapper process per run (counted in the task's RAM); output lines are not timestamped by the daemon (as on Windows today); TQ_METRIC series and warn/error counts collected before the restart are kept in the database but the in-memory series restarts. Remote workers are unaffected (they use leases).

## Restarting without losing work (drain, hand-over, shutdown stage)

| Goal | Command | What happens |
|---|---|---|
| Restart now, keep adoptable runs | `tq restart` | Asks the stopping daemon to leave runs started with `adopt_on_restart=1` alive; the new daemon adopts them. Refuses for runs that cannot be adopted (use `--force` to stop those). |
| Slow restart: let running tasks finish, start nothing new | `tq drain on`, wait until `tq drain status` says 0 running, `tq restart` (a daemon start turns drain off; config key `admission_drain`) | No local admission and no remote worker claim while draining; queued tasks show `admission drained`; Force / Start now from the UI still go through. |
| Stop the daemon but keep runs | `tq stop-daemon --keep-runs` | Same hand-over as restart, without starting a new daemon. Plain `tq stop-daemon` stops and re-queues every running task, so it refuses while any run. |

On Windows no signal reaches the daemon (it has no console), so `tq stop-daemon` writes `daemon.stop` into the tq home; the daemon removes it and shuts down as above. A daemon that does not answer within 10 s (older version, or hung) is killed instead, and the next start reports a dirty restart. If it answered but does not exit, run `tq stop-daemon` again to kill it.

While the daemon is shutting down (signal received, runs being handed over or stopped) `GET /api/status` carries `lifecycle: {shutting_down, shutdown_since, keep_runs, draining}` and the web UI shows an amber banner: "shutting down — N task(s) keep running and are adopted by the next daemon" or "… are being stopped and re-queued"; in drain mode a "Drain mode" banner. The banner appears on the next poll after the signal; if the UI cannot reach the daemon at all it shows the red offline banner instead.

## Dry-run: `tq plan` / `GET /api/plan`

`tq plan [N] [--json]` (and `GET /api/plan?limit=N`, 1–200) shows, read-only, which queued tasks the scheduler would start next. It walks the real queue order (priority, then fairshare) through the shared pure `evaluate_task` engine (same filters as the live tick / worker claim), then charges each accept its **declared** `resources` against the host soft CPU/RAM/VRAM budget. For running tasks it holds back only the part of their declared share that they do not use yet (newest sample of the last two minutes). Learned resource estimates, live service probes and the P6 headroom hold are not simulated, so the output has `approximate: true`: a task shown as `START` may still be held back by the real tick. The JSON also carries `headroom` (CPU cores / RAM GiB / VRAM GiB free after running tasks), and each resource-checked task carries `need` (its declared resources) and `free` (headroom left after the tasks ranked ahead of it would start). `tq why` and the drawer's **Why?** button show the same need-vs-free numbers.

## Daily GPU-hour budget (`max_gpu_hours_day`)

A project limit alongside `max_tasks` / `max_gpu_vram_gib` (Config page, `/api/project-limits`; 0 = unlimited). Once the project's GPU tasks (tasks declaring `gpu_vram_gib` > 0) have used that many wall-clock hours since **UTC midnight** — finished runs plus the elapsed time of running ones, clipped at midnight — further GPU tasks stay queued with `block_reason` "project max_gpu_hours_day=… reached". CPU-only tasks and already-running tasks are unaffected, and `force_run` bypasses. The budget resets at 00:00 UTC. It applies to both local admission and remote worker claims. `tq plan` simulates it: a project whose budget is spent shows its GPU tasks as blocked, `--json` carries a `gpu_budget` map (`limit_hours`, `used_hours`, `remaining_hours`), and the text output prints one "GPU budget" line per budgeted project. It does not charge hours for tasks the plan itself would start.

## What the computer reports

Every 10 seconds the sampler thread reads what the host says about itself, and once a minute the daemon stores the average in `host_samples` (60 days, this computer only). Nothing here changes scheduling unless you turn on one of the limits below.

| Signal | Windows | Linux / macOS |
|---|---|---|
| CPU load | yes | yes |
| CPU speed and package power | yes (power: where Windows has an energy meter) | no |
| Memory commit (RAM + page file promised to programs) | yes | no |
| CPU temperature | only on PCs that report a thermal zone | Linux sensors |
| Busiest disk | yes | Linux |
| Presence: seconds since the last key or mouse input, session locked | yes | no |

Presence never includes program names or window titles, and `/api/health` leaves it out.

**CPU speed** is compared with the best speed this machine kept up while it was busy (95th percentile of the stored busy minutes, at least 30). A power limit that is always active is therefore part of the "best": the figure shows slowdowns *beyond* the usual.

**Read it with `tq report host`** after a week or two. The two tables at the end answer "how many tasks at once?": how much longer tasks take next to others, and how much work gets done per minute by declared cores. They are estimates from finished runs of similar tasks.

**Limits (off by default, local machine only, a forced start ignores them, and with nothing running one task may always start):**

- `commit_limit_pct` (try 90): Windows refuses new memory when commit reaches 100 %, even with RAM free.
- `cpu_speed_min_pct` (try 70): no new starts while the CPU is full and slower than this share of its best.
- `cpu_capacity_mode: weighted`: the CPU limit counts a performance core as 1, its second thread as 0.25, an efficient core as 0.55 and a low-power core as 0. A 6 + 8 + 2 core laptop with 22 threads then has about 12 cores to give out instead of 22. A task that declares more than that still runs, alone.
