# ADR 0006 — Resource estimator

## Status

Accepted

## Context

YAML often omits RAM/VRAM; declaring zero used to bypass gates.

## Decision

`estimate_task_resources` takes `max(declared, history p95, sibling/group, default)`. Literal `resources.ram_gib: auto` (and GPU) means “undeclared”. Outliers can be dropped; operators can `tq hint reset`.

## Consequences

- Safer admission for undeclared tasks.
- Bad peaks can still skew hints until reset.
