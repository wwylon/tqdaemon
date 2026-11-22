# Messaging examples

Each file is validated by `tests/test_messages.py`. See [docs/messaging.md](../../docs/messaging.md).

| File | Where it goes | What it shows |
|---|---|---|
| `minimal.yaml` | `<root>/.tqdaemon/project.yaml` | One project-local folder of messages for problems and advice |
| `inbox-markdown.yaml` | `<tq home>/messaging.yaml` | A shared inbox folder per project (the antigravity house format), warnings and project news only |
| `agent-mcp.yaml` | `<root>/.tqdaemon/project.yaml` | An agent that polls `drain_messages` for everything but successes |
| `webhook-slack.yaml` | `<tq home>/messaging.yaml` | Failures to a Slack-compatible webhook, HMAC signed |
| `operator-global.yaml` | `<tq home>/messaging.yaml` | Operator defaults for every project plus a rate limit |
| `task-notify.yaml` | a task YAML in `experiments/operator_queue/` | Per-task override: add a channel, silence another |
