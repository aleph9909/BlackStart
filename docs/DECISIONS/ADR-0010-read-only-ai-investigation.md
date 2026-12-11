# ADR-0010 — Read-only AI investigation

## Status

Accepted in Phase 9, merged in PR #10. Phase 11 reuses this boundary in the
operator workstation.

## Context

Telemetry and the detached twin have distinct authorities. Diagnostic reasoning needs
access to both, but historical observations, modeled futures and the Phase 7 evaluator's
privileged truth must retain separate provenance. Controller commands have no role in
that application boundary.

## Decision

Use a single Responses API provider behind a typed tool loop. The production and scripted
provider share strict dispatch and structured report validation. Restrict historian queries
to a view-only PostgreSQL login, fixed statements and bounds. The view keeps legacy
compatibility and exposes the run ID and publication mark without access to raw outbox
payloads. Use allowlisted repository sections and fixed Phase 6 monitoring queries for
engineering and service health. Accept only operator-approved detached Phase 8 checkpoints
and a small declarative forecast interface. Store application-issued evidence IDs and
validate their presence and source type before accepting a report.

## Alternatives considered

Reusing the Phase 5 repository would require access to raw MQTT payloads and would share a
writer-oriented migration and connection lifecycle. A narrow reader projection gives the
investigator only the needed provenance. A general agent framework and vector store add
tool and storage surfaces for a small fixed corpus. An in-process live scan handle would
make ownership harder to enforce and could expose privileged fault context.

## Consequences

One diagnostic service can reconstruct bounded histories and test plausible explanations
without sharing physical authority. It depends on source retention and quality, approved
operator inputs and provider availability. Citation validation checks identity and source
type. Narrative correctness and calibrated causal reasoning remain empirical evaluation
questions. Phase 10 actuation requires a separate design and review.
