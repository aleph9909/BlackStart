# ADR-0005 — Read-only edge acquisition boundary

Status: Accepted

## Context

Phase 3 presents one controlled plant through real OPC UA and a device-local P-101
Modbus interface. Phase 5 will need one telemetry stream without depending on transport
objects. Reading the simulation bridge directly would conceal protocol behavior and
give an acquisition component access to operator requests it does not need.

## Decision

Implement independent real clients in `packages/edge`, importing only static canonical
definitions, server identity and the shared Modbus map. Neither acquisition source
imports server adapters, ProtocolRuntime, physics, controls or simulator services.
The gateway has no command interface and performs no plant write operations. Phase 2
remains the sole final command authority; existing Phase 3 operator interfaces persist.

Use OPC UA monitored-item subscriptions for all read-only canonical tags with explicit
publishing/sampling/queue/discard parameters. Use two contiguous Modbus FC4/FC2 poll
batches because the device supplies no subscription mechanism. Sharing data-only wire
contracts prevents map divergence without making server objects the edge domain model.

Normalize into frozen typed `TelemetryRecord` values with names/units/classification,
protocol/endpoint, quality/raw status, native source time, receive time and source metadata.
UA simulation epoch time remains source time, distinct from actual edge/server UTC.
Modbus source time stays null; there is no honest equivalent native metadata to infer.
Acquisition does not determine simulation time or change physical/control determinism.

Each source owns connection health and bounded deterministic retry. UA reconnect creates
a fresh session and monitored items; Modbus recreates its socket client. Expected source
failure cannot stop the other source. Reconnect/resubscription belongs with acquisition,
not the server, downstream persistence or control system. No disconnected-period samples
are fabricated or claimed recovered.

Retain dual-protocol observations under the same canonical identity with distinct source
metadata. Cross-protocol agreement is a comparison, not replay deduplication. Suppress
exact same-generation transport events using a bounded FIFO identity window; retain new
native/observed times, quality changes and new generations. Expose process-local sequence
and JSON-ready schema version 1 for later consumers. New gateway records carry one UUID4
`source_run_id` created by the `EdgeGateway` constructor and attached in its shared emit
boundary before deduplication. It spans both protocols and every reconnect; source
generations remain independent and increment on successful reconnection. New instances
receive new run IDs, so deterministic repeated experiments cannot alias prior runs.

Identity v2 prepends `[2, source_run_id]` to the legacy hash input with unchanged JSON
encoding. Schema v1 adds `identity_version=2` and `source_metadata.source_run_id`. Missing
run identity retains the exact legacy v1 hash and payload shape; decoding verifies the
matching version rather than upgrading stored events. No run identity originates in
physics, controls or persistence. See EDGE_GATEWAY.md for the complete algorithm and
legacy limits. Do not claim persistent or distributed exactly-once delivery.

Use a bounded in-memory FIFO, drop oldest with an explicit counter and a clean async
consumer/close boundary. All queue mutations execute synchronously within one event loop.
This bounds slow-consumer memory without introducing Phase 5 infrastructure. Default
capacities are 1024 output records and 4096 dedupe identities. Disk durability,
store-and-forward guarantees, MQTT, persistence and downstream fan-out remain deferred.

## Consequences and evidence

The gateway handles real protocol loss and resumes independently; it cannot recover data
never delivered during an outage. Standard subscriptions are observations, not one-event-
per-scan guarantees. Modbus poll timestamps and UA source timestamps remain incomparable
clock domains. Finite buffer/window eviction permits explicit loss or old replays.

Real network tests verify identity/value/quality/time normalization, two-batch reads,
unchanged operator requests, cross-protocol quantization, independent listener restarts
and fresh-session telemetry recovery. Bounded-buffer/dedupe tests and a real pending
Modbus transaction cancellation test cover lifecycle limits. The full engineering
contract and executable demonstration are in [EDGE_GATEWAY.md](../EDGE_GATEWAY.md).
