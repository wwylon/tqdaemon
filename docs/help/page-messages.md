---
id: page-messages
title: Messages
summary: What tqdaemon told projects, and whether anyone acknowledged it.
ui_pages: [messages]
audience: [human]
guide_anchors:
  web-ui: page-messages
---

**Messages** lists what tqdaemon told projects: advice (YAML warnings, RAM-hint outliers), project news (renamed, moved) and task problems. Each row shows the project, severity (`info`, `warn`, `action`), the kind, the text, a repeat count (`×3` = the same message happened again inside the dedupe window) and the channels it was sent to.

- **Acknowledge** closes a message; acknowledged ones are hidden unless you tick *Show acknowledged*.
- The sidebar badge counts open `warn` / `action` messages.
- The header project filter limits the list to one project.
- Which kinds a project receives, and where they are written (a folder such as an inbox, a webhook, an MCP agent), is set per project, see the *Project messages* guide. `tq messages check <project>` shows the effective setup.
