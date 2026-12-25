---
id: page-usage
title: Usage
summary: Historical utilization and cost trends.
ui_pages: [usage]
audience: [human]
guide_anchors:
  web-ui: page-usage
---

**Usage** shows CPU core-hours, GPU hours and running time per project for the period you choose, compared with the same length of time before.

- **Over time**: hours, or the share of each project. The pale dashed parts after "Now" are expected from the queue.
- **Each project over time**: small graphs on a common scale; click a name to see only that project.
- **When the computer is busy**: average use by weekday and hour.
- **Forecast against reality**: one forecast a day is kept and compared 24 hours later.

Correlate with `tq report` and MCP `report` for aggregate error codes and run counts over the same window.

The summary table's **VRAM·h today (UTC)** column shows VRAM GiB·hours since UTC midnight: live attributed VRAM (GiB) × wall time, stored as `usage_snapshot.gpu_seconds` (despite the column name). When the project has a `max_gpu_hours_day` budget it reads `used / limit` and turns red once the budget is exhausted (the scheduler then holds back further GPU tasks; see `tq plan`).
