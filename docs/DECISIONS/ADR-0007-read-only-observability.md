# ADR-0007 — Read-only observability over durable history and service snapshots

Status: Accepted for Phase 6.

## Context

Phase 5 already supplies typed PostgreSQL process history, acquisition-run identity,
transactional MQTT intent and independent health snapshots. Engineers need a real UI
without creating another process database, protocol acquisition client or command path.
Signal age, subscription stability and service connectivity have different meanings.

## Decision

Provision four standard-panel Grafana dashboards and stable PostgreSQL/Prometheus
datasources. Process queries use typed history, canonical tags, stored quality and
edge-observed UTC; synthetic year-2000 source time is never calendar time or latency.
Numeric quality failures create gaps; latest bad safety observations become UNKNOWN.
Held state presentation is labeled and does not append fabricated observations.

Use official prometheus_client in the existing edge/pipeline service composition.
Export existing health/counters rather than reimplementing reconnect state. One source
failure total and protocol-neutral commit/PUBACK timing hooks supply missing monitoring
facts. Observer failures are isolated and counted. An asynchronous cached pending-outbox
query runs independently of scrapes; unknown values are NaN, not zero. Histograms measure
observed-UTC-to-commit and outbox-creation-to-PUBACK respectively. No tag values or
unbounded identity/endpoint/error labels enter Prometheus.

Give Grafana schema USAGE and SELECT on typed telemetry only through a dedicated login.
Do not grant access to the outbox, migration metadata, writers or administrative roles.
Disable UI edits and use a Viewer session. Role ACL tests remove the read-only transaction
default to prove actual denial. Tighten PUBLIC rights only in the isolated stack database.
No migration or durable event-identity change is needed.

Provide Docker Compose plus a native, checksum-pinned Grafana/Prometheus acceptance lab.
The independent demo driver reuses the established control/safety scenario; viewers and
exporters never receive a control capability. Real datasource queries, four separate
service outages, reader denials and rendered browser screenshots prove the complete path.
Required-infrastructure CI fails instead of silently skipping when services are missing.

## Alternatives and consequences

Putting all process telemetry in Prometheus would duplicate Phase 5 historical truth
and encourage a second tag model. Custom frontend/SVG/React controls or unsigned plugins
would add a command/UI surface and deployment burden without an implemented requirement.
Hand-generated exposition would discard the maintained official client. SQL per scrape
would tie ingestion resources to external polling frequency. Using the writer account
in Grafana would make arbitrary datasource SQL a write capability despite read-only panels.

The result is inspectable and automatically reproducible, with actual units, command
ownership, quality and clocks. Costs are two real monitoring services, bounded sampling
lag, pending-backlog query work, and local development deployment limits. Native Grafana
backend plugins require Unix sockets and PostgreSQL requires a non-root process account.
These limitations are explicit rather than replaced with mock dashboards.

Phase 1 physics, Phase 2 final authority, protocol access, edge run identity and the
transactional outbox remain intact. Metrics are observations, never an input to control.
No alarm acknowledgment, fault laboratory, retention policy, twin, AI or later phase is
implemented. Full contracts and commands are in [OBSERVABILITY.md](../OBSERVABILITY.md).
