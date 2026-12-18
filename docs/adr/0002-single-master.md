# ADR 0002 — Single master lease

## Status

Accepted

## Context

Only one process may admit tasks and mutate the queue; dual writers corrupt state.

## Decision

A `master_lease` row fences the active daemon (`host:pid:instance`). Workers and CLI mutations talk to that master over HTTP. Soft-restart and yield-master transfer the lease deliberately.

## Consequences

- Failover needs a standby + migrate path (I3), not active-active.
- Identity is stronger than hostname alone (pid + instance uuid).
