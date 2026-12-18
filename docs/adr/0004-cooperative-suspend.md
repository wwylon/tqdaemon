# ADR 0004 — Cooperative suspend / hold

## Status

Accepted

## Context

Preempting GPU/RAM work by SIGKILL loses progress; tasks need a chance to checkpoint.

## Decision

Tasks use `tq_client` (or C++ client): progress heartbeats, exit 75 suspend, in-process hold. Daemon sets control files / `stop_requested`; scripts checkpoint and exit cleanly when asked.

## Consequences

- Non-cooperative scripts only get hard stop.
- Hold keeps RSS/VRAM reserved until unhold.
