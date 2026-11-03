# ADR-0006 — Durable telemetry transactions and MQTT outbox

Status: Accepted

## Context

Phase 4 owns real industrial acquisition and a normalized asynchronous record stream.
Its memory buffer and replay window do not survive process exit. External subscribers
and later diagnostics need transport plus durable typed history without acquiring
industrial values again or adding command authority.

## Decision

Consume Phase 4 TelemetryRecord directly. Reuse schema v1 JSON and retain canonical
identity, type/unit/classification, quality, provenance and distinct source/observed
clocks. MQTT is a telemetry-only event bus: no subscriptions, command namespace,
command parser or plant writer. Phase 2/3 authority boundaries stay unchanged.

Use aiomqtt's async MQTT 5 client against standard Mosquitto, QoS 1, retain false.
Canonical dot-separated names become slash-separated topic segments under
`blackstart/v1/telemetry`, followed by `opcua` or `modbus`. Independent protocol
observations remain independently consumable rather than being reconciled or collapsed.

Use asyncpg and explicit PostgreSQL SQL with typed nullable scalar columns, quality,
source metadata and query indexes. Ordinary PostgreSQL satisfies current scale and
acceptance; TimescaleDB adds no demonstrated requirement and remains unnecessary.
Versioned/checksummed packaged SQL migrations replace implicit per-record schema changes.

Atomically insert telemetry and MQTT outbox intent in one transaction. PostgreSQL commit
is the durability boundary. A unique Phase 4 event_id makes exact replay harmless;
outbox event/topic uniqueness prevents duplicate intent. Database surrogate IDs remain
storage identities. New gateway records use acquisition-run identity v2: one UUID4 is
created at gateway construction, attached before edge deduplication, and shared by both
protocols across reconnect generations. Hash input prepends version/run ID to the exact
legacy identity list. Independent identical experiments therefore persist separately;
first committed observation still wins for an exact same-run replay.

Keep payload schema v1 with additive identity version/run metadata. Legacy envelopes
without those fields retain their exact original identity-v1 verification and serialized
shape, including their old collision limitation. Existing outbox BYTEA payload storage
already preserves the fields and is the historical reconstruction source: no query column
or migration is needed, and committed migration 0001/checksum remains unchanged. Unknown
or inconsistent identity versions fail explicitly; legacy payloads remain readable.

An independent publisher selects pending rows by increasing ID, publishes QoS 1 and
marks them only after PUBACK. Failed/pending rows survive broker outages and process
restart, preserving the exact committed event/run identity regardless of any new gateway
or publisher runtime in the restarted process. A crash or database failure after PUBACK but before the mark can replay an event;
delivery is at least once, not distributed exactly once. One publisher per schema is
the supported deployment; no multi-worker leases or global chronology are promised.

Preserve UA synthetic simulation epoch source time separately from actual observed UTC,
server UTC and database ingestion/publication clocks. Modbus source time stays null.
Typed query columns retain instants; exact durable payload bytes retain original timestamp
offsets and identity for history reconstruction. Published outbox payloads therefore
remain retained until a future explicit retention/envelope-storage migration.

During a database outage, one current unconfirmed record plus a bounded drop-oldest
ingress queue can wait in memory. Overflow and unconfirmed shutdown records are counted.
Durable MQTT store-and-forward begins after PostgreSQL acceptance; it cannot preserve
unlimited events generated while the database itself is unavailable. Both sinks retry
transient failures with bounded backoff; schema/auth/data/programming failures surface.

History includes alarm/command observations and ingest/publication provenance, not
authenticated operator-command audit or tamper-evident evidence. No command workflow
or actor identity is invented. Phase 6 owns visualization, service metrics, telemetry
lag and control-loop observability; these remain unimplemented.

## Consequences and evidence

Real PostgreSQL/Mosquitto integration covers typed constraints, rollback, replay,
history, independent sink loss, finite ingress overflow, cleanup and an actual publisher
process restart with pending durable data. Full-stack acceptance keeps the physical
simulation and read-only gateway alive through both sink outages. Native isolated
processes in CI provide reproducible health-checked lifecycle control without relying
on external hosted services. Development security and finite-memory/identity/delivery
limits remain explicit in [TELEMETRY_PIPELINE.md](../TELEMETRY_PIPELINE.md).
