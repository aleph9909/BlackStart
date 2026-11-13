# Domain Model

## Commands and dynamic state

All objects are frozen dataclasses. Physical fields use SI and unit suffixes.

| Type | Fields / responsibility | Validation |
|---|---|---|
| `NormalizedCommand` | Retained Phase 0 controller output | Finite fraction in [0, 1] |
| `PumpCommand` | `.value`: fraction of pump rotational speed | Bounded fraction |
| `ChillerCommand` | `.value`: requested fraction of rated cooling | Bounded fraction |
| `PlantInputs` | `heat_load_w`, `pump_command`, `chiller_command` | Finite nonnegative load; command types cannot be swapped |
| `PlantState` | Only `supply_temperature_k`, `return_temperature_k` | Positive finite K; no global chiller-temperature floor |

`PlantState` represents dynamic physical state at a single instant. Only these two
inventory temperatures carry thermal memory. It contains no flow, head, cooling power
or evaporator leaving-temperature observations.

## Equipment observations and transitions

| Type | Fields / responsibility | Temporal meaning |
|---|---|---|
| `PumpObservation` | Volume/mass flow, head, differential pressure | Algebraic operating point used in the interval |
| `ChillerObservation` | Requested/actual cooling power, leaving temperature | Computed from interval flow and previous return temperature |
| `EquipmentObservations` | `pump`, `chiller` | Groups equipment behavior for one integration interval |
| `StepResult` | `previous_state`, `inputs`, `observations`, `next_state` | Physical transition returned by `plant.step(state, inputs, dt_s)` |
| `SimulationSample` | `start_time_s`, `end_time_s`, `transition` | Transition during `[start_time_s, end_time_s)` |

The sample's previous state is at `start_time_s`, its next state at `end_time_s`.
Inputs are held constant across that interval, and observations are the exact equipment
values used to advance its energy balances. The first 1 s sample starts at 0 and ends
at 1; the second starts at 1 and ends at 2. The evaporator outlet is not falsely attached
to the state at the end. The CLI's `time_s` column is `end_time_s`; its temperatures are
`transition.next_state` and equipment columns are `transition.observations`.

Observation powers/flow/head/pressure are finite and nonnegative; actual cooling cannot
exceed request. Outlet temperature is positive finite K when a stream exists and `None`
at zero flow. An already-colder inlet passes unchanged with zero active cooling.
Commands remain independent even when flow limits actual cooling. No observations or
states are mutated during a step.

## Hydraulic configuration ownership

`PumpConfig` owns `full_speed_shutoff_head_m` and `pump_curve_coefficient_s2_m5`.
`HydraulicLoopConfig` owns `system_resistance_s2_m5`, `water_density_kg_m3` and `gravity_m_s2`.
`PlantConfig` composes these with the chiller and thermal inventory configuration.
`CentrifugalPump.operating_point(command, loop)` combines the pump and hydraulic curves;
changing loop resistance does not change intrinsic pump parameters. No fault framework
or controllable valve is introduced by this boundary.

## Orchestration and API evolution

`SimulationConfig` holds step count/timestep, SI load/initial temperatures and default
commands. `InputChange(start_s, inputs)` describes a piecewise-constant experiment.
Schedules start at elapsed zero and strictly increase; off-grid changes apply at the
first subsequent interval start. An injected clock must match the configured timestep.
Elapsed schedule time remains relative to run start even for a nonzero clock origin.
Samples expose absolute simulation start/end times.

The retained controller uses its existing °C interface and returns `NormalizedCommand`;
the optional runner adapter converts to `ChillerCommand`. It cannot change pump speed.

The initial Phase 1 mixed `PlantState`/`sim_time_s` sample API is intentionally replaced.
Consumers now obtain state, inputs and observations through the explicit transition;
`PumpState`/`ChillerState` become `PumpObservation`/`ChillerObservation`. The physical
signature stays `plant.step(state, inputs, dt_s)`, returning a `StepResult`.

Phase 2 types below implement in-process control authority. Phase 3 adds protocol tags
and minimal model availability below; injected faults, sensor quality normalization and
approval workflows remain future work.

## Phase 2 control types

Control types live in `packages/control/models.py` and their algorithm modules, keeping
the foundational physical domain independent of control implementation. Dataclasses are
frozen; enums distinguish modes and equipment operating states.

| Type | Responsibility |
|---|---|
| `ControlMode` | AUTO or MANUAL normal ownership |
| `EquipmentStatus` / `EquipmentState` | Operating state and credited simulated time |
| `PIDConfig` / `PIDState` / `PIDObservation` | Explicit tuning/memory and SP/PV/error/P/I/D/raw/output/saturation/tracking |
| `PlantControlRequest` | Run/stop intent, mode, SI setpoint, independent typed manual commands, reset |
| `PlantControllerConfig` | PID, AUTO pump speed, flow threshold, state delays, alarm thresholds/qualification |
| `ChillerPermissives` | Individual pump-running, minimum-flow and no-trip proof plus derived aggregate |
| `ChillerInterlocks` | Loss-of-flow and pump-unavailable operating trips |
| `AlarmState` | Identity, condition, active, pending qualification time |
| `PlantControlState` | Pump/chiller statuses, PID memory, mode, last applied physical pump/chiller commands, alarms |
| `PlantControlOutput` | Updated state, intent, final physical inputs, gates, PID, owners, derived equipment requests |
| `ControlChange` | Elapsed scenario time, control request and external W load |
| `ControlledSample` | Original timestamped physical sample plus its interval-start control output |

A false equipment run request means stop requested. `plant_state` is a derived supervisory
status; it is not added to physical state. The original `run_simulation` and all Phase 1
domain types remain unchanged. PID/flow proof use start-of-interval quantities; physical
resulting temperatures are at interval end. Exact timing and boundaries: CONTROLS.md.

`last_pump_command` records each final physical pump input. During shutdown SEQUENCE
revalidates and holds it, falling back to configured AUTO speed if it cannot meet
minimum flow. Owners reflect actual command selection; the current MANUAL request
cannot override rundown. Both stored-command/fallback flow and previous interval flow
remain subject to the hard gate. The reusable equipment state enum supports FAULTED;
only CH-01 currently has a modeled trip source. P-101 fault sources are deferred.

## Phase 3 canonical industrial representation

| Type | Responsibility |
|---|---|
| `TagDefinition` | Unique canonical name, scalar type, engineering unit, R/RW access, meaning, source/target, classification and timing basis |
| `TagValue` | Scalar or unavailable value, numeric simulation timestamp, GOOD/UNAVAILABLE |
| `Access` / `DataType` / `Timing` / `Quality` | Explicit protocol-neutral semantics, independent of UA and Modbus |
| `ProtocolRuntime` | Immutable completed tag snapshot and atomic pending `PlantControlRequest` replacement; one-scan reset consumption |
| Modbus `Register` | Shared static unsigned/scaled wire presentation of a canonical tag, never canonical state |

The bridge receives the physical/control components of `ControlledSample`; it imports no
simulator services or physics. Requested setpoint/mode/manual commands remain distinct
from applied scan setpoint/mode, PID output, final physical command, equipment state and
interval observations. Tags convert SI only for presentation. Unavailable zero-flow
leaving temperature remains missing; measured/model zero flow is GOOD zero. Full tag
semantics, timestamp bases, register encodings and request ranges live in PROTOCOLS.md.

UA DataValues materialize each completed canonical snapshot for standard server data-change
subscriptions; they are presentation objects, never authoritative domain state. They retain
canonical quality/source timestamps and add server wall UTC. Application/product URIs
identify the server/product separately from the information-model namespace. The Modbus
P-101 map presents pump measurements/state/owner and manual speed intent only; plant
RUN/reset and the chiller flow-permissive bit are not device-local and are unmapped.

## Phase 4 normalized observations

| Type | Responsibility |
|---|---|
| `PointSpec` | Canonical name, presentation type/unit and semantic classification |
| `TelemetryRecord` | Frozen scalar/quality observation with explicit protocol, endpoint, native source and observed time, metadata and process sequence |
| `SourceMetadata` | Address, session generation, source clock domain, raw status, server time, error and optional acquisition `source_run_id` UUID |
| `EdgeQuality` | GOOD, UNCERTAIN, BAD, UNAVAILABLE, COMMUNICATION_ERROR, DEVICE_ERROR |
| `SourceHealth` | Independent connection state, last receive/error, failures and successful reconnects |
| `EventDeduplicator` | Bounded process-local exact-event identity window |
| `EdgeBuffer` | Bounded FIFO, drop-oldest counter and async drain/close semantics |

Phase 4 reuses definitions, not Phase 3 server objects or TagValue as its event model.
UA source datetime preserves the simulation epoch; Modbus lacks native source time.
Both carry edge receive UTC. Six Modbus input values reuse existing canonical names;
three discrete names are derived control-state aliases (`pump.p101.running`, `.starting`,
`.stopping`), not new physical state. Request-intent tags are excluded from acquisition.
The JSON-ready schema/version, quality mapping, identity algorithm and limits are
defined in EDGE_GATEWAY.md. Consumers need no protocol node/register response types.

## Phase 5 storage and delivery representations

| Type / representation | Responsibility |
|---|---|
| Existing `TelemetryRecord` | Sole normalized telemetry input/output model; schema v1 with additive run ID and identity version 2 for new gateway records |
| `DatabaseConfig`, `MqttConfig`, `PipelineConfig` | Validated endpoints, bounded capacities, retry and drain policy; credentials excluded from repr |
| `HistoricalEvent` | Database row ID and ingestion time wrapping the exact restored edge record |
| `OutboxEntry` | Bounded publication selection: database ID, canonical topic and immutable serialized payload bytes |
| `SinkHealth`, `PipelineHealth` | Independent sink connectivity, successful commit/publication, failures, backlog and loss/progress snapshots |
| `telemetry_events` | Unique event identity, constrained typed scalar columns, first-class quality/provenance/clocks and indexed history |
| `mqtt_outbox` | Transactional publication intent and mutable acknowledgement/attempt bookkeeping |

Database IDs and outbox IDs are storage/processing identities, not plant chronology or
canonical tag identity. Each gateway instance creates one acquisition-run UUID at
construction, shared by both protocols and retained through per-source reconnect generations.
Identity v2 prepends version/run ID to the legacy event-hash input; repeated deterministic
runs stay distinct. Payload schema v1 gains additive identity/run metadata. Legacy records
without those fields keep the original v1 hash and shape, verified without silent upgrade.
Exact envelope bytes preserve the identity across historical reconstruction, MQTT retry and
publisher restart, with no schema migration or new query columns. The unique event ID means
first committed observation wins on exact same-run replay. Matching dual-protocol observations remain
separate. A GOOD null or mismatched typed column is invalid; missing non-GOOD values
retain null/quality. Native unsigned UA status uses BIGINT. Full schema and timestamp,
identity, retention and audit boundaries are in TELEMETRY_PIPELINE.md.


## Phase 6 monitoring representations

| Type / representation | Responsibility |
|---|---|
| `ServiceMetrics` | Service-only exporter of existing gateway/pipeline health, bounded labeled counters, real-clock histograms and cached backlog |
| `OutboxStats` | Pending count and oldest pending creation time from existing durable rows, not process history |
| `LatencyObserver` | Protocol-neutral optional notification after commit/PUBACK, isolated and counted on failure |
| Grafana JSON / datasource provisioning | Read-only presentation of typed history and service monitoring; stable UIDs, units, quality and observed UTC |
| Prometheus samples | Monitoring observations with bounded labels; no second canonical process-tag model |

Query-time state seeds/held settings are labeled presentation, never persisted plant
observations. Signal age is a stored-observation property and cannot alone establish
source health. Unknown monitoring is NaN; missing/bad process data remains unavailable.
No existing physical/control type or durable event identity changes in Phase 6.

## Phase 7 experiment types

The laboratory uses typed fault kinds, category/target contracts, declarative checks,
an immutable lifecycle ledger and a per-run trace. Simulation faults use interval start,
canonical temperatures retain interval-end source time, and communication events also
record actual wall time.

## Phase 8 detached state

The versioned checkpoint composes existing physical, controller, configuration and
operator intent dataclasses. It adds the exact clock, scan count, pending-request
acceptance times and optional deterministic Phase 7 scheduler state.

See the [digital twin guide](DIGITAL_TWIN.md).

## Phase 9 diagnostic evidence

Evidence has a version, local ID, source, time domain, retrieval parameters and limitations.
Reports cite these IDs as observations, documentation or simulated results. Stored records
preserve native historian event IDs and distinct clocks. See [AI_INVESTIGATOR.md](AI_INVESTIGATOR.md).

## Phase 10 proposal and execution records

The proposal binds a typed recommendation to a registered investigation and plant
instance. Policy decisions and operator approvals bind the operating context and
policy version. A durable attempt records Phase 3 acceptance independently of
Phase 2 application and the physical outcome. These records live in the operations
ledger. See [Phase 10](CONSTRAINED_AI_OPERATIONS.md).
