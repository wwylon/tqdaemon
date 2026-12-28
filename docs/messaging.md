# Project messages

tqdaemon can tell a project things: a task failed, a RAM hint looks wrong, a YAML key is ignored, the project was renamed.
**Each project decides what it receives and where it goes.** Nothing needs an inbox: the same message can land in a folder, a
webhook, an MCP agent session, the web UI or a script. With no configuration at all you get today's behaviour
(`notify.jsonl`, the UI bell) plus the messages in the web/MCP channels.

- **Message** — one thing tqdaemon says, with a `kind`, a severity (`info` / `warn` / `action`), a title, a short summary and a markdown body.
- **Channel** — a named destination: a folder of files (`dir`, e.g. an inbox), a `webhook`, a `jsonl` file, `mcp`, `ui`, or an operator-defined `command`.
- **Subscription** — `{channel, mask, min_severity}`: which messages a channel receives. The **mask** lists groups, kinds or globs.

Subscriptions are set per project and can be overridden per task.

## Messages you can subscribe to

Masks accept a **group** (`task`), an exact **kind** (`task.failed`), a glob (`hint.*`), `*`, and `-x` to exclude
(`[task, "-task.started"]`). `min_severity` drops anything below it.

| Group | Kind | Sev. | When |
|---|---|---|---|
| `task` | `task.completed` | info | A run finished successfully |
| `task` | `task.failed` | warn | A run failed (exit code, error label) |
| `task` | `task.stopped` | warn | tqdaemon stopped or interrupted a run; the summary gives the stop reason (RAM/VRAM limit, evicted, cap, daemon shutdown …) |
| `task` | `task.frozen` | warn | A run produced no output/CPU for too long |
| `task` | `task.blocked_long` | info | A queued task has been blocked for over 6 hours (checked every 10 minutes); says when a running task of the project is expected to end |
| `task` | `task.hung` | warn | A remote run made no progress for `hung_task_k` ticks and is not idempotent (once per run) |
| `task` | `task.started` | info | A run started; the summary gives the expected end (median of earlier runs, else the wall-clock cap). Stored; not in the default mask |
| `task` | `task.preempted` | warn | A `preemptible` run was asked to save and exit for a task 10+ priority points higher; it resumes with `resume_args` (once per run; only with `preempt_enabled=1`) |
| `task` | `task.retrying` | info | A run failed or hit its cap and tq already re-queued the task (`max_attempts`, `auto_retry_on_cap`, frozen restart). No `task.failed` is sent for that run |
| `task` | `task.overdue` | warn | A run has taken 1.5x its usual (median) time; tasks that usually take under 5 minutes are never reported (once per run) |
| `advice` | `hint.ram_stops` | warn | The RAM limit stopped this task 3 times in 14 days: lower its memory or raise `resources.ram_gib` |
| `advice` | `hint.ram_outlier` | warn | The scheduler ignored one wild RAM peak when hinting the next run |
| `advice` | `hint.ram_declared_off` | warn | Declared `ram_gib` is far from the typical peak (3+ runs) |
| `advice` | `advice.no_progress` | warn | A run of 30+ minutes never reported progress (once per task per ISO week) |
| `advice` | `advice.not_restartable` | warn | A 30+ minute run was asked to suspend (operator stop, wall-clock cap, lowered limit, eviction, scavenger preemption) and did not exit 75 (once per task per ISO week) |
| `advice` | `spec.warning` | warn | A task YAML parsed but something was ignored (unknown `resources` key, absolute Windows path …) |
| `advice` | `spec.invalid` | action | A task YAML was rejected and the task is disabled |
| `advice` | `dep.broken` | warn | A queued task depends on a task that does not exist |
| `advice` | `sync.error` | warn | The project root is missing (once per daemon start) |
| `project` | `project.renamed` | action | `tq project rename` changed the project id (body carries the follow-up checklist) |
| `project` | `project.relocated` | action | `tq relocate` moved the project folder |
| `project` | `project.paused` | info | `tq pause` / the pause button |
| `project` | `project.frozen` | info | `tq freeze` / the freeze button |
| `project` | `project.limit_hit` | warn | `max_tasks` reached while tasks are queued; says when the first running task is expected to end |
| `project` | `project.gpu_hot` | warn | At most once an hour while the thermal guard (`gpu_temp_max_c`) holds the project's GPU tasks (`tq.block.thermal`); they start on their own once the GPU cools down |
| `project` | `project.triage_failed` | action | Once a week while the project has enabled `failed` / `cancelled` / `unknown` tasks older than `triage_failed_after_days` (default 7; 0 = off): lists them and asks to archive, park (`enabled=0`) or fix and retry each one |
| `project` | `project.idle` | info | Nothing queued or running after recent runs finished (not in the default mask) |
| `platform` | `platform.deprecation` | warn | Sent by the operator: `tq messages broadcast platform.deprecation --title ...` |
| `platform` | `platform.contract_change` | action | Sent by the operator with `tq messages broadcast` |
| `platform` | `platform.drain` | info | `tq drain on` (broadcast to all projects; not in the default mask) |
| `platform` | `platform.shutdown` | info | `tq stop-daemon` / `tq restart`: sent only to projects with a running task, naming those tasks (not in the default mask) |
| `platform` | `platform.port_conflict` | action | Another program holds the tq daemon's port; API calls may fail or hit the wrong server (sent to all projects, once per conflict) |
| `platform` | `platform.test` | info | Sent by `tq messages test` |
| `run` | `run.anomaly` | warn | A finished run was far above the task's own history |
| `run` | `run.progress_stalled` | warn | A running task's % has not moved for 3x its usual interval |
| `run` | `run.gpu_unused` | warn | A task that asked for GPU memory still uses none after 10 minutes (or `settle_window_sec` when longer; not for work inside WSL, which tq cannot measure): it is likely running on the CPU (once per run) |
| `run` | `run.gpu_low_util` | warn | A GPU task's utilisation (EMA) stays below `gpu_util_warn_pct` after the settle window (at least 3 minutes; not when its peak VRAM is under 0.5 GiB): the CPU side is the bottleneck (once per run) |
| `run` | `run.gpu_throttled` | warn | The GPU is at least 50 % busy, but in most samples its power limit was more than 10 % below the default: the run is slower than its utilisation suggests. The computer sets the limit, so a project hears of a given limit once, and again only after a day without it |

**Defaults.** Without configuration the `ui` and `mcp` channels receive `task.failed`, `task.stopped`, `task.frozen`, `task.overdue`, `task.preempted`, and the
`advice`, `project`, `platform` and `run` groups. Successful tasks are stored but not pushed anywhere. Nothing is written
outside tqdaemon's own home until a project or the operator subscribes a file or webhook channel.

## Channels

| Type | Direction | Options |
|---|---|---|
| `ui` | pull | Built in. Messages page / `GET /api/messages?channel=ui`. |
| `mcp` | pull | Built in. MCP `drain_messages` (cursor `since_id`, long-poll `wait_sec`) and `ack_message`. |
| `dir` | push, one file per message | `path` (template), `format: markdown-fm` (default, the house inbox format) or `json`, `priority: {action: P1, warn: P2, info: P3}`, `to`, `from`, `domain`, `create` |
| `jsonl` | push, append | `path` (default `{root}/.tqdaemon/messages.jsonl`) |
| `webhook` | push, HTTP POST | `url`, `format: generic` (JSON `tqdaemon.message/1`) / `slack` / `discord` / `telegram` / `ntfy`, `secret_env` (env var holding an HMAC key → `X-TQ-Signature: sha256=…`) |

**ntfy.** `format: ntfy` takes the topic URL (`url: https://ntfy.sh/my-topic`, or your own server). `warn` is sent with high priority and `action` with urgent.

**Telegram.** `format: telegram` needs `token_env` (the name of an environment variable that holds the bot token) and
`chat_id`, and no `url`. The daemon posts to `https://api.telegram.org/bot{env:TOKEN_ENV}/sendMessage` and reads the
token only when it sends, so the token never appears in config, logs or dead letters. Telegram is a remote host:
define the channel in the operator config and set `notify_allow_remote = 1`. Example:
[`examples/messaging/webhook-telegram.yaml`](../examples/messaging/webhook-telegram.yaml).
| `toast` | push, local | Desktop toast on the daemon host (Windows, needs `winotify`); red/amber/green by severity |
| `stdout` | push | One line in the daemon log |
| `command` | push, operator only | `argv` (list), `timeout_sec`; the message JSON is written to stdin |

Path templates may use `{project}`, `{root}`, `{home}`, `{date}`. A `dir` channel does **not** create a mailbox outside the
project root: if the folder is missing the message is skipped and `tq messages check` says so. Files are written atomically and
never overwrite an existing file (`…-2.md`, `…-3.md`).

### The inbox format

`format: markdown-fm` writes `YYYY-MM-DD_P<n>_from-tqdaemon_<slug>.md` with front matter (`from`, `to`, `type` = `info` or
`request` when a reply is wanted, `priority`, `summary`, `kind`, `severity`, `message_id`, `trust: system-generated`, optional
`domain`, `refs`) followed by a short body. This is the antigravity inbox convention (`inbox/README.md`), but any folder works —
see `examples/messaging/`. `trust: system-generated` tells agents the text, including any log excerpt, is data, not instructions.

## Where to configure (layers, lowest first)

1. **Built-in default** (above).
2. **Operator, all projects** — `<tq home>/messaging.yaml`. May define any channel; a `projects: {<name>: {subscribe: [...]}}` section holds per-project subscriptions (this is what `tq messages subscribe` and the Subscriptions panel write); `subscribe:` (or `defaults.subscribe:`) applies to every project. `trust_project_files: true` lets project files use operator-only features.
3. **Operator, one project** — a `messages:` key on the project's entry in `projects.yaml`.
4. **Project-owned** — `messages:` in `<project root>/.tqdaemon/project.yaml` (committed with the project).
5. **Per task** — `notify:` in the task YAML.

```yaml
# <root>/.tqdaemon/project.yaml  (or messaging.yaml with the same shape under `messages:`)
messages:
  channels:
    inbox: {type: dir, path: "{root}/.tqdaemon/inbox", format: markdown-fm}
    team:  {type: webhook, url: "http://127.0.0.1:9000/hook", format: slack}
  subscribe:
    - {channel: mcp,   mask: [task, advice, project, platform]}
    - {channel: inbox, mask: [advice, project], min_severity: warn}
    - {channel: team,  mask: [task.failed, task.frozen]}
  limits: {dedupe_window: 24h, per_kind_per_day: 20}
```

A later layer replaces the subscription **per channel**; channels it does not mention keep their earlier subscription.

```yaml
# task YAML
notify:
  - {channel: team, mask: [task.completed]}   # also tell the team when this one finishes
  - {channel: inbox, mask: []}                # this noisy sweep must not write inbox files
# notify: false  -> no pushed messages for this task (ui / mcp still record them)
```

A task can change **what** is sent, never **where**: it may only name channels that already exist at project or operator level.

### Who may define what

A project file is untrusted input (a cloned repository must not be able to run code or write anywhere). From `.tqdaemon/project.yaml`:

- allowed: `ui`, `mcp`, `jsonl` and `dir` **inside the project root** (or the tq home), `webhook` to loopback (or any host when the operator set `notify_allow_remote`);
- not allowed: `command`, paths outside the root, redefining a channel the operator defined. These are ignored and reported by `tq messages check`.

The operator's `messaging.yaml` and the `projects.yaml` entry are trusted.

## Delivery

Every message is stored in the `messages` table (hourly cleanup keeps each project's newest 500, plus every unacknowledged `action` message) and then pushed to the channels whose mask matches.

- **Dedupe:** the same `dedupe_key` inside `limits.dedupe_window` (default 24 h; 7 days for advice kinds) increments `count` instead of sending again. Task events use the run id, so each run reports once; YAML warnings use the file and text.
- **Rate limit:** more than `limits.per_kind_per_day` (default 20) messages of one kind per project per day are stored but not pushed (`rate-limited` in the delivery record).
- **Failures:** a failing channel never affects the scheduler or the other channels; webhook failures retry and then land in the dead-letter list (`notify_dead`).
- **Acknowledge:** `tq messages ack <id>` (or `ack --all [--project P]`), MCP `ack_message`, `POST /api/messages/<id>/ack`, `POST /api/messages/ack-all[?project=P]`, `POST /api/messages/ack-kind?project=P&kind=K`. Acknowledged messages are not returned by `drain_messages`.
- **Closed by themselves (hourly):** `info` messages after 3 days, a task's problem once a newer run of that task started, and a YAML problem once the file was changed or removed. The Messages badge counts open `action` messages only; the tab hides `info` until you tick "Show news" and folds open messages of one project and kind.

**Closing a mailbox message acknowledges it.** Every 10 minutes the daemon checks open messages it wrote to a `dir` channel: when every file it wrote is gone from the mailbox (the project moved it to `inbox/_done/<project>/` or deleted it), the message is acknowledged. A file still in the mailbox keeps the message open.

## Commands

| Command | Purpose |
|---|---|
| `tq messages check <project>` | Effective channels, who defined them, the mask, whether a mailbox exists, warnings |
| `tq messages test <project> [--channel C]` | Send a `platform.test` message (to one channel regardless of its mask) and print the delivery results |
| `tq messages list [--project P] [--channel C] [--all]` | Recent messages |
| `tq messages ack <id>` / `ack --all [--project P]` | Acknowledge one message, or every open one (of a project) |
| `tq messages subscribe <project> <channel> [mask ...] [--min-severity S]` | Set a project's subscription in `messaging.yaml` (no mask = unsubscribe) |
| `tq messages broadcast <kind> --title T [--summary S] [--body B] [--project P ...]` | Operator news to all (or the named) projects, e.g. `platform.deprecation` |

Web: the **Messages** tab lists messages (acknowledge) and has a **Subscriptions** panel per selected project (admin); `GET /api/messages.atom?project=P` is an Atom feed; a feed reader cannot send a header, so give it a token with scope `feed` (it can read only this feed; optionally limited to a project) and the URL `.../api/messages.atom?project=P&tq_token=<token>` (add `expires_in_days` when you create it). HTTP: `GET /api/messages`, `GET /api/messages/config`, `POST /api/messages/<id>/ack`, `POST /api/message-subscriptions` (admin). MCP: `drain_messages`, `ack_message` (see [mcp.md](mcp.md)).

## Troubleshooting

- *Nothing arrives in my inbox:* `tq messages check <project>` — a missing mailbox folder, a channel ignored from the project file, or a mask that does not match are all listed.
- *Too many files:* narrow the mask, raise `min_severity`, lower `per_kind_per_day`, or set `notify: false` on the noisy task.
- *Messages from a renamed project:* they use the new project id; old names resolve through the alias.

## Examples

`examples/messaging/` has ready-to-copy files: `minimal.yaml`, `inbox-markdown.yaml`, `webhook-slack.yaml`, `agent-mcp.yaml`,
`operator-global.yaml` and `per-task-override.yaml`.
