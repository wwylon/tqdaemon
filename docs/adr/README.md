# Architecture Decision Records

Short ADRs for durable tqdaemon design choices (C-054).

| ADR | Title |
|-----|-------|
| [0001](0001-sqlite-single-writer.md) | SQLite as the queue store |
| [0002](0002-single-master.md) | Single master lease |
| [0003](0003-pull-workers.md) | Pull-based remote workers |
| [0004](0004-cooperative-suspend.md) | Cooperative suspend / hold |
| [0005](0005-gpu-lease-ttl.md) | GPU lease TTL + holder fingerprint |
| [0006](0006-resource-estimator.md) | Resource estimator (declared ∪ history) |
