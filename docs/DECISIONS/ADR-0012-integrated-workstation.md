# ADR-0012 — Integrated operator workstation

## Status

Implemented on the Phase 11 review branch.

## Context

The operator needs one interface for current simulated conditions, historical
context, detached experiments, investigation evidence and trusted-operator
audit records. The signal clock, historian observation clock, decision
authority and experiment identity already belong to different components.

## Decision

Keep the existing simulation owner and industrial acquisition stack. Publish
a small completed-scan observation document by atomic rename and mount that
directory read-only in FastAPI. SSE refreshes a same-origin React interface.
Process history uses fixed typed lookups via the Phase 9 SQL view. Prometheus
supplies service observations and Grafana remains the full observability UI.

Run detached Phase 7 and 8 workflows with their existing scenario, checkpoint
and comparison contracts. Give Phase 9 the same approved detached registry and
existing tool loop. Allow one bounded evidence job at a time and persist actual
manifests and artifact files. Use a consistent, read-only SQLite export of the
local Phase 10 ledger for audit visualization.

## Alternatives considered

Serving FastAPI directly from the owner would share the control bridge and
decrease failure isolation. Running duplicate direct industrial acquisition in
the workstation would repeat edge work and still provide sparse subscription
samples for stable states. Using only the historian would leave the overview
unable to present a coherent complete scan during subscription or sink outages.

## Consequences

Reads observe trusted owner output without acquiring request authority.
The workstation can detect stale exports independently of industrial
communications. Portable file snapshots require a single owner writer and one
web worker per artifact directory. The initial stack requires a private host
and authenticating tunnel. The optional model is server-side. Phase 10
approvals and execution retain their existing Unix identity boundary.
