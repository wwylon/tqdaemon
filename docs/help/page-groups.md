---
id: page-groups
title: Groups
summary: Bulk view and actions by YAML group name.
ui_pages: [groups]
audience: [human]
guide_anchors:
  web-ui: page-groups
---

The **Groups** tab aggregates tasks by YAML `group` field. Stop or retry all members of a group from here, or jump to the queue with a group filter applied (**View in queue** also selects the group's project).

Set and project chips (same as Queue) narrow the list: `?set=` scopes to a project-set subtree, and project chips multi-check within that scope (`?project=` / `?projects=`).

Groups are labels for operations — they do not change scheduler priority. Compare with **suite** for enable/disable of related tasks.
