# CONTEXT.md

## Current phase

**Phases 0–10 are merged into main.** Phase 10 PR #11 merged at
`065b39b1814804642c2104611d7f5d8199c88990`. Phase 11 implements the integrated
operator workstation on its review branch. See [ROADMAP.md](ROADMAP.md) and
[acceptance](docs/ACCEPTANCE.md) for gates and remaining verification.
BlackStart is a local deterministic Python 3.12+ chilled-water learning model. Phase 1
physics and Phase 2 PID/equipment/safety source remain unchanged. Phase 3 adds a canonical
tag model, real OPC UA and one P-101 Modbus TCP server using asyncua and pymodbus.
Phase 4 adds real read-only network acquisition, normalized telemetry, independent source
recovery and bounded in-memory delivery without changing physics/control authority.

## Authoritative runtime

`python -m services.simulator --scenario controls` calls
`services.simulator.controlled.run_controlled_simulation`; its default complete run is
1230 s at 1 s steps. The controlled runner injects the existing pump operating-point
resolver into `PlantController`, passes explicit immutable control/physical state,
receives final `PlantInputs`, calls `ChilledWaterPlant.step`, advances the injected clock
and emits `ControlledSample(physical, control)`.

The constant, Phase 1 acceptance and optional proportional demonstrations retain
`run_simulation` and their original interfaces. Physics imports no controls and never
reads wall-clock time. Industrial networking is a separate local orchestration path below.

## Physical truth and units

Independent `PumpCommand` and `ChillerCommand` carry fractions in [0, 1]. `PlantInputs`
adds a nonnegative external load in W. `PlantState` contains only instantaneous
supply/return K. `StepResult` exposes before state, interval inputs/equipment observations
and after state; `SimulationSample` explicitly timestamps `[start_time_s, end_time_s)`.

The closed loop has a quadratic centrifugal pump and separately configured hydraulic
resistance, an ideal flow/temperature-limited evaporator, and two conservative well-mixed
water inventories. Pump/system configuration ownership is unchanged. At full speed:
20 kg/s, 20 m head. Chiller rated capacity: 500 kW; maximum evaporator drop: 8 K;
minimum active-cooling leaving envelope: 4 °C. Already-colder inlet water passes without
invented heating. This envelope is not a global validity bound or a control trip.

Euler requires `dt <= 1/[m_dot*(1/M_s + 1/M_r)]` at nonzero flow (12.5 s at full
speed with default inventories). Physics neither clamps telemetry nor changes its
energy equation `Delta_E = (Q_load - Q_cooling)*dt`. See docs/PHYSICS.md.

## Control truth

`packages/control/pid.py` implements explicit directional P/I/D with derivative on
measurement, configured sample time, bounds, reset, conditional-integration anti-windup
and external output tracking. CHWS error is PV−SP; positive error requests more cooling.
Default Kp=0.3, Ki=0.003, Kd=0, bias=0.6, bounds=[0,1], SP=280.15 K.
AUTO pump speed is fixed at 0.8; no pressure network or pump PID is invented.

The reusable equipment machine supports OFF, STARTING, RUNNING, STOPPING and FAULTED.
CH-01 has an implemented trip path; P-101 has no modeled trip source. Pump degradation changes hydraulic performance without introducing a pump trip source.
Pump start/stop timers are 3/5 s; chiller timers are 5/3 s. START starts pump, proves
running/flow, starts chiller and grants PID/manual authority. STOP immediately removes
capacity, then completes chiller shutdown before pump rundown. Trips latch the chiller
FAULTED and require STOP/reset followed by START.

`PlantController.step` is the single final physical command owner. AUTO chooses configured
pump/PID commands; MANUAL chooses typed operator commands. Both pass the same sequence
and hard safety gate. Chiller permissives individually expose pump RUNNING, flow proof
and no hard trip. Flow proof checks both preceding physical flow and the existing
algebraic pump model at the selected current command. Flow loss or pump unavailable
during chiller STARTING/RUNNING/STOPPING trips immediately, including same-scan manual speed loss.
MANUAL never bypasses hard interlocks. The lab can reduce actual modeled circulation and exercise the existing flow trip.
There is no external hard-trip input.

During orderly STOP, sequencing owns the actual pump speed through chiller shutdown
and pump rundown, even when the same MANUAL request sets pump speed to zero. Control
state retains the last applied pump command; the existing pump resolver must establish
minimum flow before holding it. Otherwise the configured AUTO command is used as fallback,
subject to the same hard flow proof. `pump_owner="SEQUENCE"` reports this real ownership.
Genuine flow loss during STOPPING still trips. The runner prevalidates the fallback's
numerical timestep bound, including for all-MANUAL schedules. Controls CLI scenarios
reject explicit fixed-input load/pump/chiller flags rather than ignoring them.

CHWS_HIGH (>12 °C) and CHWS_LOW (<5 °C) have 0.5 K hysteresis and 5 s qualification;
they are advisory. LOSS_OF_FLOW and CHILLER_TRIPPED announce immediate safety conditions.
No acknowledgement workflow exists. Control snapshots expose operator/derived requests,
mode, equipment states/timers, individual permissives, interlocks, alarm condition/active/
pending time, owners, final physical inputs and PID terms/raw/output/saturation/tracking.

## Timing and verification

Controls execute at interval start using start temperatures and previous interval flow;
final inputs are held through unchanged physics; resulting temperatures are observed at
interval end. Control sample time exactly matches simulation/clock dt. Timers and
qualification use explicit credited simulation seconds; changes are scan-quantized.
Off-grid scheduled changes apply at the next interval start, relative to run origin.
See docs/CONTROLS.md for exact timer/qualification and mode-transfer conventions.

The complete acceptance run starts at 10 s, steps load 300→400 kW at 400 s, settles
near 7 °C, trips at 800 s when MANUAL commands zero pump speed, resets at 810 s,
restarts at 820 s, recovers near 7 °C, stops at 1200 s and is OFF at 1209 s.
CLI time is interval end; an event at 800 s appears in the 801 s row.

The baseline main commit d8ede92d95119528cefb240d52c221e79a802053 includes merged Phase 2
PR #3 and 271 passing tests (186 Phase 1 plus 85 control cases). Phase 3 adds 35 checks,
for 306 total on merged main a33413b912f4cd914268c18fbd96e3754642395a (Phase 3 PR #4).
Phase 4 adds 51 cases for 357 total. All original tests remain unchanged. Ruff, strict
mypy and pytest pass; all Phase 1–4 demonstrations exercise the real runtime paths.

## Phase 3 protocol truth

`packages/protocols/tags.py` owns 41 unique canonical definitions: scalar type, unit,
access, meaning, source/target, classification and simulation timestamp basis. `TagValue`
contains value, simulation seconds and GOOD/UNAVAILABLE. `ProtocolRuntime.publish` accepts
the physical/control components of a completed `ControlledSample` without importing a
service into a package. It projects an immutable snapshot and accepts validated atomic
updates to one pending `PlantControlRequest`; it cannot mutate physical/control state.

`python -m services.industrial_protocols` composes unchanged controls/physics, fixed-step
clock and both real servers in one asyncio event loop. A scan contains no await; only
orchestration sleeps for wall pacing. Full-speed timestep preflight protects future valid
manual writes. Short synchronous locking protects bridge snapshot/request replacement.
Concurrent writes preserve unrelated request fields; same-field conflicts use arrival
order. Identical scan-boundary requests reproduce exact Phase 2 samples. Network arrivals
are not themselves a deterministic schedule.

OPC UA: asyncua >=2.0.1,<2.1, `opc.tcp://127.0.0.1:4840/blackstart/`, project namespace
`urn:blackstart:industrial`. Variables have deterministic canonical-name string NodeIds;
objects group Plant/ChilledWaterLoop/Supply/Return, Equipment/Pump_P101/Chiller_CH01,
Controls/CHWS_Temperature_Control, Safety/Permissives/Interlocks/Alarms and System/Simulation.
The only writable variables are request.run/reset/mode, control.chws.setpoint (4–20 °C),
pump.p101.manual_request and chiller.ch01.manual_request (0–100 %). Pending mode/setpoint
are distinct from applied scan mode/setpoint; PID output is distinct from final command.
Native scalar types, EUInformation and per-item clean write rejection are tested.
ApplicationUri `urn:blackstart:server` identifies the application, ProductUri
`urn:blackstart` the product; the model namespace remains `urn:blackstart:industrial`.
After each completed canonical publication, orchestration awaits
`OpcUaServer.publish_snapshot`: asyncua server-side writes materialize full DataValues
and trigger standard data-change notifications. Canonical read callbacks are restored
after materialization so pending requests stay fresh for ordinary reads. Real clients
subscribe to changing CHWS, flow, outlet temperature and manual pump request; values,
availability transitions and simulation source times agree with canonical snapshots.
Default StatusValue filtering does not notify constant values for timestamp changes alone.
No client acquisition or independent UA model lives inside the Phase 3 server; the
Phase 4 subscriber below consumes standard network notifications.

Modbus: pymodbus >=3.13.1,<3.14, `127.0.0.1:1502`, device 1, P-101 VFD. Input registers
30001–30006 expose flow/head/DP/final speed/state/owner; discrete inputs 10001–10003 expose
RUNNING/STARTING/STOPPING. Holding 40017 (wire address 16) requests manual pump speed
(unsigned 0–10000, 0.01 %), the sole writable device address. Plant RUN/reset coils
00001/00002 and the chiller flow-permissive input 10004 are removed. The entire coil
area is unsupported; no local motor-start or pump fault-reset API is invented. OPC UA
supplies supervisory intent, Modbus supplies device-facing pump intent through the same controller.
Analog scales are 0.01 engineering units, big-endian bytes, single words. No telemetry
holding aliases exist. Unsupported coil/mask/combined access and invalid ranges/addresses
are rejected; real byte-level acceptance is tested.

Both protocols consume one canonical truth and never import physics or each other.
Writes only enter `PlantControlRequest`; `PlantController.step` retains sole final
command authority, mode ownership, sequencing, hard flow/pump/trip checks, trip latch
and shutdown retention. Reset is a one-scan pulse and still requires STOP plus later START.
Network success means accepted intent, not completed action. Phase 10 submissions use this request bridge through the locally authenticated owner.

Source time stays simulated: controls/algebraic observations at interval start, resulting
inventory temperatures at interval end, request fields at the last completed boundary at
acceptance. UA SourceTimestamp uses synthetic 2000-01-01 UTC + simulation seconds, while
ServerTimestamp is wall UTC of the read or address-space publication. Before samples and for zero-flow evaporator
outlet, missing values are UNAVAILABLE (UA BadNoData/Null, Modbus exception 04 if mapped).
This is minimal model availability, not sensor/stale/communications quality normalization.

The real-client demonstration starts both servers, proves shared pump values, changes
CHWS 7→8 °C (about 6.986→8.005 °C after settling), rejects telemetry writes, and proves
unsafe MANUAL intent cannot energize the chiller. Real integration checks also prove
startup/shutdown, stable browse identities/types/units/times, invalid writes, same-scan
trip, reset latch, orderly shutdown and concurrent network access. See PROTOCOLS.md and
ADR-0004 for the full contract, register map and reproducible commands.

## Phase 4 acquisition truth

`packages/edge` obtains telemetry only through real clients: asyncua subscriptions to
35 read-only canonical tags, and pymodbus FC4 inputs 0–5 plus FC2 status bits 0–2.
Static namespace identity and P-101 map definitions are shared data-only modules;
server map/access and canonical definitions are unchanged. Percentage projections use
floating-point scale factors so valid integer-zero STOP commands retain declared Double
values instead of causing Modbus exception 04. Physical/control behavior is unchanged. Three Modbus status identities name
existing RUNNING/STARTING/STOPPING bits, not new sensors or physical state.

Frozen `TelemetryRecord` contains name, scalar/type/unit/classification, protocol/endpoint,
native source timestamp, observed UTC, quality, generation/raw status/server time/error,
process sequence and event identity. `to_dict()` exposes JSON-ready schema version 1.
Each `EdgeGateway` constructor generates one UUID4 `source_run_id`; its shared `_emit`
attaches it before deduplication for both protocols and failure records. It survives
reconnects while per-source generations increment. Fresh instances receive fresh IDs.
Identity v2 prepends version/run ID to the legacy hash list. New payloads add
`identity_version=2` and `source_metadata.source_run_id`; absent fields retain exact legacy
v1 hash/shape/verification, including legacy collision limits. Downstream consumers never
regenerate acquisition identity.
UA source time remains synthetic 2000-01-01 UTC + simulation seconds; server/observed
UTC stays separate. Modbus source time is null. Failed reads never become GOOD zero.
The edge quality enum supports GOOD, UNCERTAIN, BAD, UNAVAILABLE, COMMUNICATION_ERROR
and DEVICE_ERROR; raw protocol statuses remain available.

Sources independently expose immutable health and retry 1/2/4/5 s capped by default.
UA recovery recreates its client, namespace lookup, session and all monitored items.
The asyncua request wrapper is translated only when its cause is an OS-level failure,
so wrapped timeouts retain this retry path. Other exceptions surface.
Modbus recreates its client and resumes contiguous batches. Transport failures do not
stop the other source. Standard UA StatusValue notifications are observations, not
scan-perfect delivery. Default publishing/sampling is 250 ms, item queue 16/discard-oldest;
Modbus poll cycle delay is 1 s. These wall-clock acquisition settings do not change dt.

The single event loop emits synchronously into bounded replay suppression (4096 keys)
and FIFO (1024 records). Overflow drops oldest with a counter. Exact same-generation
UA source events deduplicate; new source/observation times, quality changes, generations
and distinct protocols remain separate. The async `next_record()` / `records()` boundary
and serialization require no transport-specific consumer logic. Everything is memory-only.

`python -m services.edge_gateway` connects to independent Phase 3 services and cannot
start or command the plant. `python -m services.edge_gateway.demo` starts the full stack
through an independent driver and demonstrates both server outages/recovery without
restarting the gateway. Real tests prove six request fields unchanged and only Modbus
read function codes, plus cross-protocol quantization and shutdown during a pending
transaction. Architectural tests forbid edge imports of runtime/server/control/physics
and write operations. See EDGE_GATEWAY.md and ADR-0005 for the complete contract.

## Phase 5 telemetry truth

The base main commit b1658728fc1d23bca39af2ec1d97837532998039 merges Phase 4 PR #5,
with 357 baseline tests passing before changes. `packages/telemetry` consumes only
Phase 4 TelemetryRecord, preserving schema v1, native scalar types, units/classification,
quality, source/observed timestamps and acquisition metadata. The final identity fix
changes only the edge output identity boundary; physics, controls, protocol servers and
command authority are unchanged. No industrial acquisition or command
implementation is imported by this package.

aiomqtt >=2.5.1,<2.6 publishes MQTT 5/QoS 1/retain false to
`blackstart/v1/telemetry/{canonical/slash/path}/{opcua|modbus}`. No MQTT subscriptions or
command topics exist. asyncpg >=0.32,<0.33 owns a small PostgreSQL pool and explicit
SQL; asyncpg-stubs are development-only. PostgreSQL 16 and Mosquitto 2.0.18 are real
acceptance infrastructure; TimescaleDB is not required.

Packaged/checksummed migration 0001 creates typed telemetry columns, unique event IDs,
quality/source/time metadata, observed-time query indexes and a durable MQTT outbox.
One transaction inserts both event and outbox or neither; replay is harmless. Database
row IDs are distinct from versioned acquisition event identity. Identity-v2 run UUIDs
distinguish identical deterministic simulations; exact same-run replay remains idempotent.
Legacy records keep v1 semantics and their collision limitation. Existing BYTEA envelopes
preserve version/run identity through history and publisher restart; no schema change or
follow-up migration is necessary, and committed migration 0001/checksum remains unchanged.

The independent publisher marks a row only after PUBACK. Broker outages accumulate
committed outbox; fresh sessions and process restarts resume pending publication. A crash
or DB failure between acknowledgement and marking can duplicate delivery. One publisher
per schema is supported; processing order is ascending outbox ID, not physical chronology.
Interrupted/error leases are terminated so a server shutdown cannot recycle a corrupt
asyncpg connection. The known protocol-state failure is treated as connection loss;
unrelated internal/schema/auth/data errors remain fatal.

Ingress defaults to 1024/drop oldest/counted, plus one current unconfirmed record. Each
sink retries with configurable 1/2/4/5 s capped backoff. Database commit is the durability
boundary; events produced during long DB outages can exceed memory and be lost explicitly.
Shutdown allows a 5 s drain and counts unconfirmed records, without claiming whether an
acknowledgement-lost transaction committed. Sink health reports connectivity, last commit/
publish, error/failures, pending backlog and loss/duplicate/progress counters.

Repository history/latest/alarms/source queries filter observed-time instants and return
HistoricalEvent wrappers containing the exact restored Phase 4 record. Payload bytes retain
original timestamp offsets and event identity. Published outbox rows remain retained for
that restoration/publication provenance. Phase 11 adds explicit paired retention
maintenance for the integrated stack. This is
telemetry history, not authenticated operator-command audit or tamper-evident storage.

The service starts only gateway/pipeline clients against independent infrastructure.
`--outbox-only` resumes durable backlog without acquisition. The disposable demonstration
owns isolated real native PostgreSQL/Mosquitto processes, starts plant intent from a
separate driver and tests sink loss/recovery. CI requires native real-service acceptance
and all demos; this managed workspace cannot run PostgreSQL as a non-root user.
Initial Phase 5 acceptance passed 424 tests in required-infrastructure CI and all Phase 1–5
demonstrations. The final acquisition-run identity fix adds 22 regression cases for
**446 total**, including repeated real simulation acquisition with PostgreSQL persistence,
exact replay, v1/v2 serialization and legacy/new outbox process restart. Reconnect and MQTT
acceptance also assert run identity preservation. Local validation passes **427 with 19
PostgreSQL cases explicitly skipped**, real Mosquitto exercised, Ruff/strict mypy clean
(58 source files), and Phase 1–4 demonstrations passing. Required-infrastructure CI must
run all 446 without skips and all Phase 1–5 demonstrations. Physics/control/protocol
implementations remain unchanged. Built-wheel verification includes the exact migration.
See TELEMETRY_PIPELINE.md and ADR-0006.

## Phase 6 observability truth

Merged main `fe08b1e1354983028bd04d548948f0205c303aa8` includes Phase 5 PR #6 and the
acquisition-run identity correction: 446 baseline tests. Before Phase 6 changes, Ruff
and strict mypy passed and the managed workspace ran 426 tests with 20 explicit missing
native-service/non-root skips. The full non-skipping Phase 5 CI passed 446 previously.

`observability/compose.yaml` launches real PostgreSQL 16.15, Mosquitto 2.0.18, an independent
scripted plant, the existing edge/pipeline service, Prometheus LTS 3.13.5 and Grafana OSS
13.3.0. Four stable-UID dashboards are generated by `services.observability.dashboards`
and file-provisioned with PostgreSQL/Prometheus datasources. The Plant Overview is home;
Controls & Safety, Equipment & Process History and Edge & Pipeline Health provide the
remaining areas. Only standard panels are required, with dark engineering layout,
actual canonical units, state/ownership timelines and no equipment command buttons.

Process history remains typed PostgreSQL telemetry. Queries use observed wall UTC and
existing tag/source/time indexes, never synthetic UA calendar time or BYTEA envelope
scans. Failed observations create null gaps and UNKNOWN states; latest bad data cannot
fall back to old healthy values. Explicitly labeled held-setting/state presentation
seeds query windows without persisting invented observations. Signal age, stable UA
subscription behavior, source health and sink health are separate visible concepts.
Legacy v1 and run-scoped identity-v2 events remain readable; no migration is changed/added.

`packages.observability.ServiceMetrics` instruments the same existing gateway/pipeline
instances in `services.telemetry_pipeline` when `--metrics-port` is selected. Official
prometheus_client provides exposition, isolated registries, process metrics and bounded
histograms. A cumulative edge acquisition-failure count and neutral post-commit/PUBACK
observer hooks provide missing monitoring facts. Modbus marks failed health before
emitting device/validation-error observations, counting a failed polling cycle once;
consumers cannot observe a failed record while that source still reports healthy. Observer failures are isolated/counted,
not a reason to abort telemetry. A separate bounded-time asynchronous query samples only
pending outbox rows; scrapes do no SQL. Unknown counts/ages and negative-clock outbox
ages are NaN. Ingest latency is observed UTC to commit acknowledgement; publish latency
is outbox creation UTC to awaited PUBACK. No plant values or unbounded identity labels
are copied into Prometheus.

Grafana uses only schema USAGE and SELECT on telemetry_events via a dedicated role,
with no outbox/metadata access or history/control write grants. Viewer access and
noneditable provisioned definitions keep the UI observational. The native acceptance
actually disables the transaction-readonly default and proves permission denials.
It executes all dashboard targets through real Grafana, checks actual values/units,
source/sink outages, stable-UA age versus session health, bad-data presentation and
unchanged operator intent; actual browser screenshots are required in CI. Native
Grafana plugins need Unix sockets and PostgreSQL needs a non-root execution account,
so the managed workspace cannot replace full required-infrastructure CI with mocks.

`services.observability.plant` is an independent demonstration/operator driver reusing
the Phase 2 schedule and unchanged IndustrialSimulation. After the original sequence
it restarts for continuous inspection. Grafana, metrics and acquisition receive no
request capability. Prometheus/Grafana histories persist in named Compose volumes;
there is no new alarm engine, retention policy or AI.
See OBSERVABILITY.md and ADR-0007 for complete commands and contracts.

## Phase 7 isolated fault laboratory

`python -m services.fault_lab` runs declarative experiments using the existing
`IndustrialSimulation` scan. A simulation-time schedule selects effective plant parameters
or submits existing validated requests. Both the physical and proof paths resolve the
same operating point. Clearing restores parameters and preserves inventories and latches.
CHWS/CHWR sensor faults alter canonical reporting after control and physics. True
controller measurements remain model-derived. The lab owns loopback listeners and can
interrupt them or a disposable broker on wall time, recording actual outage/recovery.
Real edge, PostgreSQL, MQTT and Phase 6 dashboards support acceptance. Local run artifacts
retain the privileged fault ledger, physical/control trace, canonical measurement trace
and actual network observations. See [FAULT_LABORATORY.md](docs/FAULT_LABORATORY.md).

## Phase 8 authoritative checkpoint and isolated forecast

`services.simulator.scan.ControlledScan` owns the synchronous industrial scan.
The industrial service adds transport and pacing around it. The fault lab adds its
deterministic schedule and effective configuration. The scan owner exports frozen
physical, control, configuration, previous-flow, pending-intent and clock state after
canonical publication. A Phase 7 owner adds active and pending deterministic faults.
`services.digital_twin` verifies versioned JSON, restores fresh branch runtimes and
writes aligned counterfactual results and reports independently of live history.
See [DIGITAL_TWIN.md](docs/DIGITAL_TWIN.md).

## Phase 9 read-only investigator

`services.ai_investigator` uses the OpenAI Responses API or a deterministic scripted provider
through the same allowlisted tool loop. The historian connection has SELECT on a narrow view
that projects Phase 5 typed observations and run/publication provenance. The CLI fixes an
observed UTC window and optional run UUID. Tools expose canonical definitions, bounded history,
engineering documents, Phase 6 monitoring and operator-approved Phase 8 detached experiments.
A structured report must cite retrieved application-issued evidence IDs of the correct kind.
The investigator has no live industrial transport, request authority or privileged fault ledger.
See [AI_INVESTIGATOR.md](docs/AI_INVESTIGATOR.md).

## Phase 10 constrained operations

A recommendation session uses validated Phase 9 evidence and a typed export. The local
Linux simulation owner reads coherent completed scans and uses deterministic, versioned
policy with a proposal-only default. The owner UID supplies exact START/STOP approvals
over a Unix socket and explicitly enables bounded setpoint authority. A separate SQLite
ledger reserves one execution attempt before the revision-checked Phase 3 request. The
owner observes controller application and the subsequent model response. Restart converts
uncertain outcomes to UNKNOWN and requires reconciliation before new execution.
See [CONSTRAINED_AI_OPERATIONS.md](docs/CONSTRAINED_AI_OPERATIONS.md).

## Phase 11 integrated operator workstation

A React workstation and FastAPI serve one same-origin application. The primary
owner exports complete scan observations to an atomic latest file, mounted read-only
by the API. Browser SSE adds age and transport visibility. PostgreSQL remains the
history authority. Workstation history uses the Phase 9 view with fixed selected tags
and sampled observed-UTC windows. Existing Grafana and Prometheus remain available.

Browser scenarios execute in isolated Phase 7 runtimes. Approved detached Phase 8
files supply comparisons and the Phase 9 forecast registry. The optional investigator
reuses the existing evidence loop and validation. The Operations workspace can read a
copy of a Phase 10 ledger. The authenticated Unix socket and command authority remain
with its separate local owner.

Root Compose provisions a private integrated stack and persistent history, pending
outbox, evidence, Grafana and Prometheus volumes. The PostgreSQL retention script
removes only previously acknowledged old event/envelope pairs after explicit
maintenance. A plant restart creates a new simulation run. See
[Operator Interface](docs/OPERATOR_INTERFACE.md), [Deployment](docs/DEPLOYMENT.md)
and [Security](docs/SECURITY.md).

## Engineering operating principles for agents and PR review

These principles are adapted from Lauren Tan's pstack/poteto-mode and tailored to
BlackStart. They govern implementation, worker prompts and PR review. They do not override
BlackStart's physical, control, safety or authority invariants above; when a generic
principle conflicts with a project invariant, the project invariant wins.

Before substantive implementation or review, read this file, `AGENTS.md`, the relevant
architecture/domain/safety docs, and the actual diff. Reconstruct current truth from source
and tests when prose disagrees. Do not reason from a stale phase description.

### Core

- **Laziness Protocol:** prefer deletion and the smallest defensible change that solves the
  real problem. New layers, abstractions and signal plumbing carry a burden of proof.
- **Foundational Thinking:** settle the authoritative types, data shapes, ownership and
  state transitions before writing downstream logic.
- **Redesign from First Principles:** when a new requirement changes an old assumption,
  shape the design as if that requirement had existed from the beginning instead of
  bolting on a side path.
- **Attack the Premise:** if multiple fixes that share an assumption fail the same gate,
  stop patching. Inventory where the state or imbalance actually lives and challenge the
  assumption itself.
- **Subtract Before You Add:** remove obsolete adapters, validators, compatibility paths,
  stubs and dead references before building on top of them.
- **Minimize Reader Load:** reduce the number of layers, hidden state and mutable facts a
  reviewer must hold in mind. Collapse one-caller wrappers and narrow mutable scope.
- **Outcome-Oriented Execution:** within an approved phase, converge on the target
  architecture rather than preserving throwaway intermediate compatibility states.
- **Experience First:** optimize the observable operator/developer result—correctness,
  clarity and inspectability—over implementation convenience.
- **Exhaust the Design Space:** for a genuinely novel architectural choice with no clear
  precedent, compare two or three concrete designs or prototypes before committing.
- **Build the Lever:** for non-trivial repetitive work, build the script, fixture, checker,
  generator or reproducible procedure that performs or proves the work instead of relying
  on manual edits and memory.

### Architecture

- **Model the Domain:** encode repeated rules in explicit domain structures, typed state
  machines and authoritative models rather than scattered conditionals and boolean soup.
- **Boundary Discipline:** validate untrusted/external data at boundaries such as CLI,
  config and future protocol adapters; keep internal business logic typed and direct.
- **Type System Discipline:** make illegal states difficult or impossible to represent;
  avoid `Any`, unchecked casts or sentinel values that hide semantic distinctions.
- **Make Operations Idempotent:** setup, migration and control-side administrative
  operations should converge to the same intended state after safe retries.
- **Migrate Callers Then Delete Legacy APIs:** when an interface is intentionally replaced,
  migrate its callers and remove the obsolete API in the same coherent wave unless a real
  compatibility requirement says otherwise.
- **Separate Before Serializing Shared State:** prefer ownership and isolated state over
  locks or coordination. Introduce serialization only when a single shared writer is a
  genuine invariant.

### Verification

- **Prove It Works:** never declare completion from compilation, green types or self-report
  alone. Exercise the real path, inspect the real output/state and inspect the final diff.
- **Fix Root Causes:** reproduce the defect first, trace symptoms to the causal boundary,
  and fix there. Guards that merely silence a failure are not a root-cause fix.
- **Sequence Work into Verifiable Units:** keep changes, commits and PRs small enough that
  each unit ends in a coherent state with an explicit check before the next begins.
- **Test Behavior, Not Implementation:** call code through the boundary its real consumer
  uses and assert observable outcomes. Avoid tests whose only value is freezing internal
  call structure.
- **Explain the Number:** before trusting a timing, performance, physics or control metric,
  state its units, baseline, limiting mechanism and what was actually measured; repeat it
  when variance could change the conclusion.

### Delegation and meta

- **Guard the Context Window:** send bulk repository reading or repetitive inspection to
  workers when useful, but return concise findings, evidence and file references to the
  main thread rather than raw payloads.
- **Never Block on the Human for Reversible Work:** make reasonable reversible engineering
  decisions and present them for correction. Do not merge, deploy, publish, delete remote
  state, weaken safety gates or take other irreversible/external actions unless the task
  explicitly authorizes them.
- **Encode Lessons in Structure:** when the same correction appears repeatedly, prefer a
  type, test, lint, runtime check, script, CI gate or ADR that prevents recurrence over
  adding another paragraph of advice.

### PR review contract

For every non-trivial PR, the implementer and reviewer should be able to answer:

1. What system truth changed, and does `CONTEXT.md` now describe it accurately?
2. Which project invariants and engineering principles materially constrained the design?
3. What is the blast radius outside the edited files and why is it safe?
4. What real runtime/test evidence proves the intended behavior?
5. Did any physical, control, protocol, safety or command-authority boundary move?
6. What remains unproven, deferred or intentionally out of scope?

A principle name without a concrete design/review consequence is not evidence that the
principle was applied.

## Known limitations and next task

Equipment curves, PID tuning and timers are illustrative. No transport delay, hydraulic
inertia, static lift, pressure network, condenser, pump heat, electrical accounting,
calibrated fluid variation, multiphase physics or real sensors exists. Control pump proof
uses model flow; no OEM lockouts, physical fault input, compressor minimum run/off time,
derivative filter, alarm acknowledgement or independent slower control scheduler exists.
Anti-windup addresses command saturation, not estimated physical capacity limitation.
Samples are retained in memory. This is not a validated design-grade model.

Phase 3 is a development-only anonymous plaintext local server with narrow tested library
extensions. No production PKI, trust lifecycle, authentication, OT segmentation or firewall
policy is implemented. Standard server subscriptions work without guaranteed delivery
of every scan; the Phase 4 edge client reconnects/resubscribes without recovering missing
upstream samples. Modbus has no per-register source timestamps/quality; UA multi-item writes
allow partial success. Requests are not durably logged. Edge buffer/dedupe are bounded,
process-local and lost on exit; old replays may pass after eviction. Cross-protocol
observations are retained separately, without reconciliation. Phase 5 adds durable
store-and-forward only after PostgreSQL commit; finite precommit memory, event-identity
scope, at-least-once delivery, one publisher/schema and opt-in database retention remain limits. Authenticated audit exists for
the separate Phase 10 owner. Hardware and browser plant control remain future work.

### Phase 6 review corrections

The pinned Grafana deployment verifies bundled plugin signatures with its embedded
public key, with network key retrieval and automatic plugin preinstallation disabled.
Signature enforcement remains enabled. This removes startup dependence on external
key retrieval. Telemetry uptime/restart panels select only the blackstart-telemetry job.
A Modbus device/validation error followed by transport failure within one poll updates
disconnected health immediately but increments failure counters only once.
