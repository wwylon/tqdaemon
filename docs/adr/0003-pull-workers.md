# ADR 0003 — Pull-based remote workers

## Status

Accepted

## Context

Remote machines must run tasks without the master opening connections into private networks.

## Decision

Workers poll/claim from the master (`dispatch: remote` / `any`). File sync is allowlisted pull/push via CAS/transfer APIs. `dispatch: remote` prefers online workers but can fall back locally.

## Consequences

- NAT-friendly; workers own reconnect.
- Admission still happens on the master using worker-reported capacity.
