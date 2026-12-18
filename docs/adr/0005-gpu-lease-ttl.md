# ADR 0005 — GPU lease TTL + holder fingerprint

## Status

Accepted

## Context

Interactive GPU work must reserve VRAM without a YAML task, without racing admission.

## Decision

Ad-hoc `gpu_leases` with TTL, priority FIFO grant, and holder fingerprint (`pid` + `pid_create_time` + host + instance + fencing `epoch`). Stale or dead holders expire; release is CAS on epoch.

## Consequences

- PID reuse cannot keep a lease alive when create_time is recorded.
- Waiting leases larger than total VRAM expire instead of blocking the queue.
