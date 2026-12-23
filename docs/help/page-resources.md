---
id: page-resources
title: Resources
summary: Live cluster and per-task resource usage.
ui_pages: [resources]
audience: [human]
guide_anchors:
  web-ui: page-resources
---

**Resources** is the first tab of the **Machine** section. Its gauges show CPU, GPU memory, RAM, queued tasks and the daemon, each with a line of recent samples (about the last 30 minutes in this browser tab). The line is scaled to that recent range, not to the machine total, so a small move is visible. The caption is the first value, the latest value and the minutes covered.

**Fits now** shows the CPU cores, RAM and VRAM still free, and which queued task would start next, or why the task at the head of the queue is blocked. It is the same dry run as `tq plan` (declared resources; estimates, mutexes and services are not simulated). It refreshes when a task starts or finishes, otherwise at most every 15 s, and only while this tab is open.

The same load is always in the menu under **This computer**: task slots, CPU cores reserved by running tasks, memory and GPU memory in use. It covers every project, whatever the project filter says; a full bar is orange. Click it to come here.

Below, the page shows current cluster CPU/RAM/GPU usage and per-running-task sparklines. Ollama sidecar VRAM may appear when tasks hold the `ollama` lock.

Use this tab when diagnosing `tq.block.resources` or planning whether to force-run under pressure.
