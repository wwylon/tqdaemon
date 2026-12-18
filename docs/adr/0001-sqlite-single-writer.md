# ADR 0001 — SQLite as the queue store

## Status

Accepted

## Context

The daemon needs a durable, local-first queue with concurrent readers (CLI, web, MCP) and one writer (the master tick / HTTP mutations).

## Decision

Use a single SQLite database per home (`queue.db`) in WAL mode. Writers go through short `BEGIN IMMEDIATE` transactions; readers use `mode=ro` where practical.

## Consequences

- Ops stay file-backed and backup-friendly.
- Scale is one workstation / lab host, not a multi-writer cluster DB.
- Schema evolves via `migrations.py` (`SCHEMA_VERSION`).
