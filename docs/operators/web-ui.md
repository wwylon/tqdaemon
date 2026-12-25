# Web UI

Operator tour for the daemon UI (`http://127.0.0.1:8765`). Live updates come from `GET /api/events` (SSE). `?` in the header opens keyboard shortcuts; **Operator help** inside that overlay opens the in-page help modal, which loads the English topics in `docs/help/`. The HTTP reference is `GET /api/docs`.

The header project filter applies to Queue counts and to Tasks, Timeline, and Schedule. The worker filter does not change the four status counts. Counts come from `GET /api/status?project=` (all tasks in that project, not only the visible page). If an SSE payload omits `status_counts`, the numbers stay as they were.

On the Queue page the project list (header and Filters) follows the other filters: status, worker, tag, group, search, Mine and Active. It holds only projects with a matching task, with the number of tasks behind the name; a set shows the sum of its projects. The chosen project always stays in the list. Other pages show every project.

**What the Queue shows first:** the **open** view, which is every task except completed, disabled and cancelled ones; pick **all** or a status to see the rest (the browser remembers the choice). The project bar shows projects that are selected, busy or failing; **+N more** opens the others with a search box. 

**The menu** has six entries. Pages that belong together are tabs at the top of the section: **Queue**; **History** (history, tasks); **Timeline** (timeline, deps, groups, schedule); **Messages** (messages, alerts; the number counts both); **Machine** (resources, workers, usage, steering); **More** (audit, API, docs). `Ctrl+K` jumps to any page by name. The former Dashboard is part of these: its running and waiting lists are the Queue page, its gauges are on **Machine**, and `?page=dashboard` opens the Queue. Filters, searches and sort orders of every page are kept when you refresh (per browser tab). **This computer** at the bottom of the menu shows the current load. On a phone the menu is a bar at the bottom, with Timeline, the reference pages, the load and the settings under **More**.

**The Queue page** lists tasks under **Running**, **Waiting** (in start order), **Failed or interrupted** and **Finished** headings while it is sorted by status; any other sort is one plain list. When several waiting tasks wait for the same thing, the Waiting heading says it once. **Needs you** at the top appears only when something needs a person: new failures, interrupted or frozen tasks, running tasks that have been silent for longer than `frozen_threshold_sec`, a stopped daemon. **Review failures** lists them, **Acknowledge** marks them as seen. The tabs are the common statuses; the **Filters** button opens the rest: other statuses, saved filters, columns, project sets, projects, tags, export. A click on a task opens its details: beside the list on a wide window (1200 px or more), over it on a smaller one.

**Next to a wait reason** there may be a button that solves it: remove a dependency that can never finish, open the limit that blocks, or show what holds the GPU memory.

**Messages:** the number in the menu counts only messages that need a person. Similar messages are one row (**+N similar** opens them, **Acknowledge all of these** closes them), and news is hidden until **Show news** is ticked. See [messaging.md](../messaging.md) for messages that close by themselves.

**Resources:** the RAM and VRAM bars mark the soft limit (no new tasks start above it) and the hard limit (running tasks are stopped above it), with a note when a limit has no effect.

**Queue sort buttons** (behind **Filters**): default is status, grouped as above. **Start order** uses `sort=order` (Timeline forecast projected start — advisory only; same caveats as Timeline; prefer a project filter on large queues). **Deps ↑** ranks by incomplete dependents. Unscoped `deps` / `order` sorts are refused when the matching total exceeds 2000 — pick a project first. Dependency lines show `Deps: met/total` plus up to three unmet dependency names (`…` when more); full chips stay in the Details drawer. See Timeline for forecast caveats.

The **health light** in the header (every page except the Queue, where **Needs you** says the same) is the queue-wide verdict from `tq health` (it ignores the project filter): 🔴 a task failed since the last acknowledge (pulsing), 🟠 acknowledged failures, cap-interrupted tasks or frozen runs, 🟢 nothing needs a human. Icons say what each count is (❌ new failed, ⚠️ acknowledged failed, ⏸️ interrupted, 🧊 frozen); hover lists the tasks, click opens the matching status filter. **Acknowledge** (shown while red) turns it amber until the next failure and is audited as `health_ack`. The tab title gets the same 🔴 / 🟠 prefix and the favicon a coloured dot, red when the daemon stops answering. API: `GET /api/health`, `POST /api/health/ack`; `/api/status` carries the same object as `health`.

**Usage** (Machine → Usage) shows per project, for today, 1 / 7 / 30 / 90 days or your own dates: **CPU core-hours** really used and their share of the computer; **GPU task hours** (running time of tasks that used GPU memory) and **GPU busy hours** (utilisation × time); **running time**, how much of it was in failed, stopped or interrupted runs, and the number of runs. Click a heading to sort. **CPU / GPU / Time** switches the graphs: the chart shows hours or the share of each project, per hour up to two days and per day above; after "Now" the pale dashed parts are the hours expected from the queue (next 3 days, or 24 h). Every project has small graphs on a common scale and its change against the same length of time before (`▲` `▼`; missing when the records do not reach back). Click a name to see only that project. Below: which hours of the week are busy (average of at least 28 days), and each daily forecast next to what happened. `≈` marks CPU figures from before the fix that stopped counting some time twice: they are cut to what the computer can do. Runs on other machines count as time only. `–` means not known: when a task is removed its runs go with it, so its number of runs and, before schema 50, its running time are gone.

**Steering** (Machine → Steering, the **Steer** button of a project on the Queue page, or `tq steer`) decides which projects go first. A level lasts until you end it, for a time you choose, or until the project's queue is empty:

| Level | Effect |
|---|---|
| First | its tasks start before all others |
| Boost | +30 priority points |
| Normal | as without steering |
| Throttle | -30 points and one task at a time |
| Only when idle | starts only when no other project has a task that can start |
| Hold | nothing new starts (the same as Block project) |

First and Boost can also allow more **tasks at once** than the project's own limit; the limits of the computer and of project sets, and CPU, RAM and VRAM, always stay. A level waits for the next free slot and never stops a running task, also not when it ends. The page shows what a change would do to the forecast before you apply it, and what else holds a project back. While a project is not Normal the header shows **Steered: N**.

**Big metric chart.** Click a small curve in a task's details to see every value the run printed (`TQ_METRIC`), read from its log: earlier runs dashed, step / epoch / time across, smoothing, logarithmic scale, drag to zoom, arrow keys for the next metric. It updates while the task runs. When the log is gone or was shortened the chart says so.

**Predicted usage** on the Timeline adds up the same for the tasks still to come in the chosen window, and the strips above the bars show the CPU threads and the GPU in use over time. A task's average CPU and GPU come from its own past runs, else from runs with a similar name, else from the project's usual ratio of used to declared cores, else from the declaration (`~` = mostly a guess). Paused and blocked tasks are left out, and tasks added later are of course unknown. `tq report usage --accuracy` shows how good it was.

Loads you start (switching tabs, the ⟳ / Refresh buttons, the project filter, Timeline hours) show a thin animated bar at the top once they take longer than 300 ms, and a page shows a spinner until its first load finishes. Background refreshes stay silent.

Language (**English / Polski / 中文 / العربية**, each named in its own language) is the select in the sidebar footer. Arabic sets `dir=rtl` and moves the sidebar to the right. Preferences (⊞) are theme **Dark / Auto / Light**, font size, quiet hours, and an **operator** name (same identity as `TQ_OPERATOR` / `X-TQ-Operator`). When an operator is set, the Queue/History default to **Mine** (tasks with matching `started_by`); **View all** (or the **all ops** chip) clears that scope. Project chips in Mine mode also narrow to projects returned by `GET /api/my-projects`. Retry / stop / hold / priority / enable (including Schedule pause and resume) on a task owned by someone else prompts **Override** (`?force=1`); matching prefs operator is enough without a prompt. Auto theme follows the OS color scheme.

The 🔔 bell lists task and alert events. Alert toasts are grouped: one toast per alert kind and error code every 10 minutes ("+N similar" counts the rest), and identical consecutive rows in the panel show once with ×N. During **quiet hours** (`HH:MM-HH:MM`, may wrap midnight) desktop notifications are muted; the bell dims with a ☾ and the panel says until when.

{{topic:page-queue}}

Queue toolbar **+ New task** opens preset YAML (CPU / regression / PyTorch / Ollama) and creates via `POST /api/cli/add` (same path as `tq submit` / `tq run`).

{{topic:page-history}}

{{topic:page-workers}}

{{topic:page-resources}}

{{topic:page-usage}}

{{topic:page-steering}}

{{topic:page-groups}}

{{topic:groups}}

{{topic:project-sets}}

{{topic:page-deps}}

{{topic:dependencies}}

{{topic:page-tasks}}

{{topic:page-timeline}}

{{topic:page-schedule}}

{{topic:page-alerts}}

{{topic:page-messages}}

{{topic:page-audit}}

{{topic:page-api}}

Token and CSRF details are in [security](../security.md).

{{topic:block-project}}

{{topic:force-run}}

{{topic:tq-metric}}

{{topic:prod-vs-dev}}

## Offline shell (PWA)

**Project page buttons:** besides Pause/Block/Limits/Stop all, a specific project has **🗄 Archive…** (preview, optional task-id pattern such as `localize_*`, runs as a background job) and **✏ Rename…** (changes the project id with its history; the old name keeps working as an alias; refused while a task of the project runs). **Banners:** red *offline* (daemon unreachable), amber *shutting down* (the daemon got its stop signal: running tasks are being handed over or stopped) and amber *drain mode* (`tq drain on`: nothing new starts).

The UI registers a service worker (`/sw.js`, served by the daemon with a cache version derived from the static asset sizes and mtimes) and a web manifest (`/manifest.webmanifest`), so it can be installed as an app and the page shell still loads when the daemon is unreachable. Static assets are fetched network-first, so an upgraded daemon is picked up immediately; the cache is only the offline fallback. `/api/*` and `/docs/*` are never cached, so offline you see the last rendered page plus an **Offline** banner, not stale queue data. Service workers need a secure context: they work on `http://127.0.0.1` / `localhost` and over HTTPS, but not on plain HTTP to another host.

## Contributing to the UI scripts

`tqdaemon/static/js/main.js` is the ES-module entry and UI boot (`tqBootApp`). It imports modules under `js/`, exposes helpers as `window.*` shims for templates/`data-click`, registers delegated actions, and boots the shell. Shared UI state lives in `js/core/state.js` (`S` / `window.tqState`). The classic `/static/app.js` shim is removed.

- `core/api.js` (fetch and SSE helpers), `core/state.js`, `core/actions.js` (event delegation), `util/format.js` (escaping and formatting), `components/logview.js` and `components/logpanel.js` (log rendering, search, run-log toggles). Other components: `components/modals.js` (generic/YAML/metrics modals and toasts), `components/notifications.js` (bell and alert panel), `components/prefs.js` (theme, font, language popup) `components/drawer.js` (task drawer), `components/sparks.js` (gauge sparklines) `components/taskactions.js` (stop/retry/force/priority, project freeze/stop-all, worker sync), `components/cfgmodal.js` (config modal and the `_sendJson`/`_postJson` helpers), `components/queuefilters.js` (saved filters, selection, bulk actions, export) `components/shortcuts.js` (keyboard shortcuts) `components/mobpicker.js` (mobile task picker), `components/filterbars.js` (project/worker selects, chips, broken-deps banner), `components/runmetrics.js` (running-task metrics and live dashboard patching), `components/fitsnow.js` (dashboard "Fits now" strip from `/api/plan`), `components/runlogs.js` (per-run log plumbing and history toggles) and `components/logdock.js` (bottom log dock). `util/labels.js` holds badges, wait/error labels and resource tags. `core/loader.js` holds the tab loader, `tqLoop` and `tqBusy`; `core/nav.js` holds tab switching and queue jumps. `core/url.js` holds URL state and project selection; `core/refresh.js` holds the refresh cycle, health/offline indicators and SSE live updates.
- `views/*.js` hold one page each: queue, machine (gauges and workers), history, usage, audit, tokens, schedule, alerts, deps, groups, resources, timeline, taskstats and docs (`views/docs.js` also holds the built-in help drawer). Every module imports the helpers it calls; only `i18n` (a classic script) and a few `window.x` flags are page-level. `main.js` still copies exports onto `window` for `data-click` actions, and ESLint's `no-undef` fails on any bare-name helper call. Node tests replace a helper by assigning `globalThis.name` (see `tests/js_stub_loader.mjs`).
- **No inline `onclick=` / `onchange=`.** Write `data-click="${tqAct([['fnName', arg, TQ_THIS]])}"`: a JSON list of calls whose arguments are data, delegated by `core/actions.js` via `registerActions` (no `window[fn]` fallback). Every function named in a `tqAct` call or in an `index.html` `data-*` attribute must be registered from `main.js`. Optional flags: `data-click-stop`, `data-click-self`, `data-click-prevent`, `data-keydown-key`. `tests/test_ui_inline_handlers.py` enforces this.
- List every new file under `js/` in the `SHELL` array in `static/sw.js` (`tests/test_pwa_shell.py` checks it) and add its shims to `SHIMS` in `tests/test_js_modules.py`.
- Test modules with Node: `tests/test_js_modules.py` for the core and shared helpers, `tests/test_js_views.py` for views. Each extracted module also has its own `tests/test_js_<name>.py` running under the Node DOM stub `tests/js_dom_stub.mjs` (`setup({ app: true })` re-runs `tqBootApp`). The stub mirrors `value=` HTML attributes onto `.value` (like a real input). Modal `onClick` handlers that kick off a POST must **return** that promise so `openModal` can await it — otherwise Node tests that `await footer.children[1].onclick()` race the fetch under xdist load (F-295).

