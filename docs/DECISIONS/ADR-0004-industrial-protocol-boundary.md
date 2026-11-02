# ADR-0004 — Protocol-neutral tags and the Phase 2 request boundary

## Status

Accepted for Phase 3. Preserves ADR-0002 physics and ADR-0003 final control authority.

## Context

Phase 2 has deterministic requests, independent commands, state machines, PID, permissives,
interlocks, fault latch and shutdown sequencing. Two industrial transports must expose
this same truth without creating another controller, ambiguous variables or writable
physical observations. Network arrival is concurrent and cannot become simulation time.

## Decision

Use a protocol-neutral immutable `TagDefinition` registry (unique names, scalar type,
unit, access, source/target, classification and timing), `TagValue` (value, numeric
simulation seconds, GOOD/UNAVAILABLE), and a shared `ProtocolRuntime`. Projection accepts
the physical/control components of `ControlledSample` without importing simulator code
into a package. It retains one immutable telemetry snapshot and pending immutable
`PlantControlRequest`; there is no adapter-to-physics path.

Separate OPC UA and Modbus adapters consume that bridge. asyncua provides real UA
nodes, browse hierarchy, deterministic string NodeIds and engineering-unit metadata.
A narrow attribute-service extension returns per-item rejection codes before any request
mutation. Remote admin is disabled. PyModbus provides a real P-101 VFD TCP device with
explicit input/discrete/holding areas and a small scaled unsigned map. The sole writable
device value is manual pump speed. Supervisory RUN/reset coils and the chiller permissive
bit are removed; no local motor-start/fault-reset semantics are invented. Its external
async datastore reads canonical values directly rather than maintaining another mirror.
The dependency minor ranges are intentionally narrow around these extension contracts.

Only existing Phase 2 request fields are writable. Setpoint and independent manual
requests are distinct from PID output, final physical commands, observations and equipment
states. Accepted writes validate types/ranges and replace request intent. At the next
scan `PlantController.step` remains the sole producer of final inputs; AUTO/MANUAL,
sequencing, hard limits, prior/current flow proof, trip latch and shutdown retention
remain unchanged. Network success promises acceptance, not action completion. Reset is
one-shot; Phase 2 still requires STOP/reset then a later START.

Single-event-loop orchestration performs request capture, controls, physics and completed
snapshot publication without yielding. Short synchronous locking also protects bridge
reads and atomic request replacement. Writes preserve unrelated fields; same-field
conflicts use arrival order. UA multi-item writes have per-item outcomes; Modbus writes
only the single mapped manual-speed holding register. There is no distributed cross-client transaction. Requests
applied at the same simulation boundaries produce exactly the Phase 2 trajectory;
wall-clock pacing controls opportunity for client I/O only and never modifies dt.

After each completed canonical publication, orchestration awaits
`OpcUaServer.publish_snapshot(snapshot)`. The adapter materializes full DataValues through
asyncua's documented server-side write API, which invokes standard data-change callbacks.
The canonical read-through callback is restored after each materialized write so pending
requests accepted between scans remain fresh for ordinary reads. UA node state is a
presentation, never another model or an input to canonical/control/physical truth. One
presentation publisher completes before another scan; no polling/buffering subsystem is
added. Real clients prove evolving monitored values, BAD-to-GOOD transitions and preserved
interval-start/end/request-acceptance source timestamps. Default StatusValue filtering
need not notify constant values for advancing source timestamps alone.

The stable ApplicationUri `urn:blackstart:server` and ProductUri `urn:blackstart` identify
the OPC UA application/product. Namespace `urn:blackstart:industrial` identifies the model,
not the application. Anonymous NoSecurity/loopback defaults remain unchanged.

Simulation numeric timestamps remain authoritative. Controls/algebraic observations use
interval start; resulting inventory temperatures use interval end; requests use the last
completed boundary at acceptance. UA source time is simulation seconds relative to a
clearly synthetic fixed 2000-01-01 UTC epoch; server time is wall UTC. Modbus has no
invented timestamp/quality fields: unavailable values cause exception 04. Before the
first sample and at zero-flow evaporator outlet, missing values remain unavailable.
This is minimal model availability, not sensor health or cross-protocol normalization.

## Alternatives and consequences

Making UA objects canonical would couple Modbus to a transport namespace. Making
registers canonical would lose units, quality and request/state distinctions. Independent
adapter state stores would introduce drift. Direct writes to physical state or final
commands would bypass the established authority and destroy deterministic safety. A
callback setter alone in asyncua cannot return per-write failure statuses; validating at
the attribute service gives explicit results. A shared mutable register bank would hide
whether writes are requests or physical truth; an external context avoids it.

Costs are library-specific extension seams, a development-only anonymous plaintext server,
no durable command audit, no transactional multi-node UA write, no guarantee that a slow
subscriber receives every scan, and quantized Modbus presentation. Tests exercise actual network boundaries,
including byte encoding and dependency quirks rather than only mocking libraries.
The source-time epoch is a presentation convention, not a claim of real-time measurement.

Phase 3 provides a normal subscribable server. Phase 4 owns subscription/polling gateway
clients, quality normalization, buffering, reconnects,
store-and-forward and duplicate handling. None is introduced here. Production PKI,
authentication/OT deployment controls, fault laboratory, historian, UI, twins, AI and
hardware are also outside this phase. See [PROTOCOLS.md](../PROTOCOLS.md) for the full
contract and reproducible acceptance demonstration.
