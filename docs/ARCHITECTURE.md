# Architecture

## Retained direct-physics experiment boundaries

```mermaid
flowchart TD
    CLI["CLI experiments"] --> Runner["Simulator runner"]
    Clock["Injected fixed-step clock"] --> Runner
    Schedule["Typed load and actuator inputs"] --> Runner
    Demo["Optional proportional chiller demo"] --> Runner
    Runner --> Plant["ChilledWaterPlant.step"]
    Pump["Pump operating point"] --> Plant
    Chiller["Ideal evaporator capacity"] --> Plant
    Plant --> Transition["Before state, interval observations, after state"]
    Transition --> Runner
    Runner --> Samples["Timestamped samples and text output"]
```

Domain dataclasses are shared by the runner, physical equipment models and observations.
Dependencies point from `services/simulator` to `packages/{domain,physics,control}`,
from physics/control to domain, and from domain to the standard library. No package
imports the simulator; physics never imports control.

## Step order

1. Select the independently specified load, pump speed and chiller capacity request for
   the interval. A scripted experiment uses elapsed time relative to run start.
2. If explicitly requested, the retained Phase 0 controller replaces only chiller
   capacity request using the current supply temperature.
3. Solve the intrinsic pump curve against the separately owned hydraulic-loop system
   curve and validate the timestep at actual flow.
4. Compute chiller heat removal using this flow and the current return temperature.
5. Calculate signed internal thermal transport; advance both inventories by explicit Euler.
6. Return `StepResult(previous_state, inputs, observations, next_state)`. Advance the
   clock and emit `SimulationSample(start_time_s, end_time_s, transition)`.

Equipment models are algebraic and hold no hidden state. The thermal state is supplied
to each step and returned immutably inside the transition. `PlantState` holds only
the two temperatures; equipment behavior never becomes part of this dynamic state.
Phase 2 can generate the same `PlantInputs` without
rewriting physical equations. Reusing the old shared command is intentionally unsupported.

## Temporal meaning and hydraulic ownership

A sample represents `[start_time_s, end_time_s)`. Its transition's `previous_state`
exists at the start; `inputs` and `observations` describe the interval; `next_state`
exists at the end. The evaporator outlet calculation uses previous return temperature.
The CLI shows interval end time, interval equipment values and resulting temperatures;
those distinctions remain explicit in the underlying types.

`PumpConfig` defines shutoff head and pump-curve coefficient. `HydraulicLoopConfig`
defines system resistance, water density and gravity. `PlantConfig` composes both,
and `CentrifugalPump.operating_point(command, loop)` combines them without mutating
pump parameters. This is configuration ownership only; no valves or faults are added.

## Physical topology

A closed loop circulates supply water to the external load/return inventory, then through
the evaporator into the supply inventory. The same mass flow serves both inventories
and the evaporator; there is no bypass or secondary loop. Equal and opposite transport
terms preserve total modeled water energy. Pump head is an operating-point observation;
hydraulic/electrical energy is outside this thermal boundary.

Supply temperature is the mixed inventory temperature. Evaporator leaving temperature is
an instantaneous stream temperature before that mixing, so they need not be equal.
At zero flow no leaving stream is observed. Water entering below the chiller cooling
envelope passes unchanged with zero active cooling. Its equipment minimum is not a
whole-plant validity rule or protection action.

## Scope

The original direct-physics experiments require no networking. Phase 3 industrial
networking, edge acquisition, persistence, experiments, the twin and the investigator
are composed separately below.
The Phase 1 scheduled input experiment introduces no equipment state machine; the separate
Phase 2 controlled runner does.

## Phase 2 authoritative controlled path

```mermaid
flowchart TD
    Intent["Operator intent and scenario"] --> Controller["PlantController"]
    State["Immutable control and physical state"] --> Controller
    Controller --> Sequence["Equipment sequence and mode ownership"]
    Sequence --> Safety["Hard permissives and interlocks"]
    PID["CHWS PID"] --> Safety
    Safety --> Inputs["Final PlantInputs"]
    Inputs --> Plant["Unchanged physical step"]
    Plant --> Sample["Physical transition and control snapshot"]
    Sample --> State
```

`services/simulator/controlled.py` composes `packages/control/{pid,equipment,alarms,models,
plant_controller}.py` and the existing plant. `PlantController` receives the Phase 1 pump
operating-point resolver as an injected callable; control does not import physics.
Domain/physics keep their original interfaces. The controller alone selects final
commands after state sequencing, mode selection and hard safety. During orderly shutdown,
SEQUENCE holds the last flow-valid physical pump command through chiller/pump rundown,
with the configured AUTO command as fallback; genuine flow loss still trips in STOPPING. The PID cannot write
an actuator independently. Alarms observe conditions; they do not substitute for interlocks.

At scan start, read physical temperatures and preceding interval flow; sequence equipment,
select current pump command, resolve its flow and gate capacity. This makes an unsafe
MANUAL speed reduction remove capacity in the same interval. Hold commands through
physics, then store end state/flow for the next scan. `ControlledSample` contains both
`SimulationSample` and `PlantControlOutput`; control memory never enters `PlantState`.
See [CONTROLS.md](CONTROLS.md) and ADR-0003 for equations, timing and measured evidence.

## Phase 3 protocol boundary

`services/industrial_protocols/runtime.py` composes the unchanged control/physical scan,
clock, shared `ProtocolRuntime` and two isolated adapters. A completed `ControlledSample`
publishes its physical/control components into canonical `TagValue`s. A protocol can
only update pending typed request fields, consumed at the next scan. It cannot update
control memory, final physical inputs, plant state, permissives, interlocks or alarms.

```mermaid
flowchart TD
    UA["OPC UA adapter"] --> Bridge["Canonical snapshot and pending request"]
    MB["P-101 Modbus adapter"] --> Bridge
    Bridge -->|"PlantControlRequest"| Control["Phase 2 final control authority"]
    Control -->|"Final PlantInputs"| Physics["Phase 1 physics"]
    Physics --> Sample["Completed controlled sample"]
    Control --> Sample
    Sample -->|"Publish components"| Bridge
```

Packages/protocols imports domain/control types but never physics, services, or the other
adapter. OPC UA address-space DataValues are a materialized presentation of the canonical
snapshot; they never feed back into plant/control truth. After canonical publication,
orchestration awaits `OpcUaServer.publish_snapshot`, using asyncua server-side writes to
invoke normal monitored-item data-change callbacks. Read-through callbacks are restored
so ordinary reads still see pending requests accepted between scans. There is one
presentation publisher, no polling task, independent UA model or gateway buffer. The live scan
is synchronous within one event loop; short bridge locks guard atomic immutable
replacement. Real network reads/writes interleave only between scans. Wall pacing remains
outside controls/physics; identical scan-boundary requests reproduce Phase 2 results.
See PROTOCOLS.md and ADR-0004 for native types, simulation/source/server timestamps,
minimal availability, authority rules, library extension seams and Phase 4 deferrals.

OPC UA ApplicationUri `urn:blackstart:server` and ProductUri `urn:blackstart` identify
the application/product; namespace `urn:blackstart:industrial` identifies the information
model. Phase 3 supports ordinary subscriptions; the separate Phase 4 edge client below
consumes them with reconnects and buffering. P-101 Modbus exposes only pump measurements,
three pump state bits and manual speed intent at holding 40017. Its former plant RUN/reset
coils and chiller permissive bit are removed. Supervisory intents remain OPC UA requests.

## Phase 4 acquisition boundary

`packages/edge` connects across real sockets to the Phase 3 servers. UA uses monitored
items, Modbus uses contiguous FC4/FC2 polling. It imports shared static tags/map/identity
definitions, never server adapters, ProtocolRuntime, controls, physics or services.
The gateway exposes no plant write API. Its independent source tasks normalize into
frozen records, assign process sequence, suppress bounded exact-event replays and feed
one bounded FIFO. Consumers use `next_record()` or `records()` and JSON-ready schema v1.

Source health/retry is independent; a failed source cannot stop the other acquisition
path. UA reconnect recreates sessions/subscriptions; Modbus recreates its connection.
Expected errors produce explicit missing-value quality records. Native UA simulation
source time is retained separately from edge/server wall UTC; Modbus source time is
null. Matching canonical tags retain distinct protocol observations.

The event-loop synchronous emit path makes queue/dedupe/sequence changes atomic relative
to callbacks. FIFO/drop counters and replay-window bounds make memory/loss explicit.
Nothing persists across process exit. The demo orchestrator may start the plant and
servers in process, but acquisition still crosses actual network interfaces. It supplies
operator intent separately before starting the gateway. Physical/control scans and
their deterministic clock remain unchanged. See EDGE_GATEWAY.md and ADR-0005.

## Phase 5 durable transport boundary

`services/telemetry_pipeline` composes EdgeGateway's async records with the separate
telemetry package. Only normalized records cross that boundary; no industrial client,
server/runtime, controller or physical state is imported to acquire data downstream.
The package has no plant command API or MQTT subscription/command ingestion path.

A bounded synchronous ingress FIFO isolates acquisition from the asynchronous database
writer. One PostgreSQL transaction creates typed telemetry and outbox intent under a
unique Phase 4 event ID. An independent MQTT 5/QoS 1 publisher selects committed pending
rows by ID and marks them after acknowledgement. Transport failure and process restart
can replay a publication; they cannot erase committed intent. Sink retry/health are
independent; database outage memory is finite and overflow is counted.

Schema v1 adds acquisition-run UUID metadata and identity version 2 for new gateway
records; legacy identity v1 remains readable unchanged. The gateway owns UUID creation
and attaches it before deduplication; telemetry transports preserve it through history
and publisher restart. Quality and native/observed/server clocks remain unchanged. SQL
TIMESTAMPTZ query columns preserve instants; exact durable payload bytes preserve original
offsets/identity for history restoration. No synthetic Modbus source timestamp or globally
ordered physical chronology is inferred. PostgreSQL commit is the durability boundary;
there is no unlimited precommit offline guarantee. Only one publisher per schema is
supported. Phase 6 observability remains separate. See TELEMETRY_PIPELINE.md and ADR-0006.


## Phase 6 read-only visualization and monitoring

```mermaid
flowchart TD
    History["Phase 5 typed PostgreSQL history"] --> Grafana["Grafana read-only dashboards"]
    Snapshots["Existing edge and pipeline snapshots"] --> Exporter["Service metrics exporter"]
    Exporter --> Prometheus["Prometheus monitoring history"]
    Prometheus --> Grafana
```

Grafana never receives industrial clients, runtime or writer credentials. A dedicated
telemetry SELECT role restricts SQL at the database boundary. Observed UTC and quality
drive process views; the synthetic UA source epoch cannot become calendar time. Stable
UA value age remains separate from independently scraped source and sink health.

Service-owned metrics observe the existing client composition rather than reacquiring
process values. Neutral commit/PUBACK timing hooks are isolated from durable progression.
Background pending-outbox sampling is separate from HTTP scrape frequency and exposes
unknown as NaN. No process tags enter Prometheus and no metric enters control logic.

The independent demonstration driver supplies scripted operator intent through the
existing Phase 2/3 path. It is separate from the Grafana/Prometheus/read-only acquisition
capabilities. Provisioned standard panels and actual query/browser acceptance, plus
Compose and checksum-pinned native setup, are documented in OBSERVABILITY.md and ADR-0007.

## Phase 7 experiment boundary

The laboratory selects effective plant parameters before the existing industrial scan.
The scan evaluates control and executes physics with the same hydraulic configuration.
A post-scan canonical temperature projection supplies reporting faults. Real adapters,
edge, persistence and observability keep their existing roles. The local experiment
ledger is separate from the canonical tags and historical process records.

## Phase 8 scan capture and isolation

The industrial service composes the synchronous controlled scan with wall pacing
and transport. The same scan serves Phase 7 and detached Phase 8 branches. Capture
happens after canonical publication at the owning orchestration boundary. Branches
restore new request bridges and use the captured clock and dynamic state.

See the [digital twin guide](DIGITAL_TWIN.md).

## Phase 9 investigation boundary

The terminal investigator owns a bounded model session, tool dispatcher and report audit.
It reads canonical definitions, a dedicated historian view, fixed engineering documents
and Phase 6 metrics. Its simulation calls enter the detached Phase 8 fork API. No live
protocol clients or request interfaces are in the investigator tool surface.
See [AI_INVESTIGATOR.md](AI_INVESTIGATOR.md).

## Phase 10 operations owner

A proposal-only model session consumes validated Phase 9 artifacts. A locally
authenticated simulator owner evaluates policy, reserves the command in a separate
SQLite audit and submits via the same Phase 3 request bridge. Phase 2 remains final
physical command authority. The service publishes read-only industrial observations.
See [ADR-0011](DECISIONS/ADR-0011-policy-governed-ai-operations.md).

## Phase 11 workstation integration

```mermaid
flowchart TD
    Owner["Primary simulation owner"] -->|"Completed scans"| API["Workstation API"]
    Owner -->|"Read-only OPC UA and Modbus"| Edge["Edge and telemetry"]
    Edge --> History["PostgreSQL"]
    Edge --> Monitor["Prometheus"]
    History -->|"View-only role"| API
    Monitor --> API
    API --> Browser["Operator browser"]
    Approved["Approved checkpoints and audit exports"] --> API
```

The workstation has separate observation, experiment and authority boundaries.
FastAPI serves the built React bundle and publishes SSE from the read-only
atomic owner export. PostgreSQL and Prometheus remain independent history and
monitoring sources. Browser jobs run existing detached Phase 7–9 workflows and
write private evidence. Operations reads a complete, read-only export from a
separate Phase 10 owner. See [ADR-0012](DECISIONS/ADR-0012-integrated-workstation.md).
