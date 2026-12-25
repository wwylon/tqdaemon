---
id: page-steering
title: Steering
summary: Put projects first or last without touching task priorities.
ui_pages: [steering]
audience: [human]
guide_anchors:
  web-ui: page-steering
---

**Steering** sets a level per project: **First**, **Boost**, **Normal**, **Throttle**, **Only when idle** or **Hold**. It lasts until you end it, for a chosen time, or until the project's queue is empty.

- A level waits for the next free slot. It never stops a running task, also not when it ends.
- With First or Boost, **tasks at once** can go above the project's own limit. Computer and set limits stay.
- Before you apply a change the page shows when the queues of the projects would be done.
- **All back to normal** ends every level.

The same in a terminal: `tq steer <project> boost --for 2h`. Every change is in the audit log.
