# ROADMAP.md

This file tracks future milestones. It does not describe implemented functionality unless an item is explicitly marked completed.

## Phase 0 — Genesis — COMPLETED

Repository documentation hierarchy, Python 3.12+ tooling, typed domain foundation, deterministic fixed-step clock, minimal chilled-water thermal model, bounded proportional controller, CLI demonstration, unit tests, and lint/type-check/test CI.

## Phase 1 — Physical plant — COMPLETED

Implemented independent typed pump/chiller inputs, quadratic pump/system hydraulics, a flow/temperature-limited ideal evaporator, two water inventories with conservative Euler balances in SI, a timestep validity bound, deterministic CLI experiments, an acceptance scenario, and engineering tests/documentation.

The shared Phase 0 physical command is removed. The optional retained proportional demo requests only chiller capacity; it does not constitute Phase 2 controls.

## Phase 2 — Controls — COMPLETED

Implemented sampled CHWS PID with explicit direction, derivative on measurement,
conditional-integration anti-windup, reset and tracking; fixed AUTO pump speed; separate
OFF/STARTING/RUNNING/STOPPING/FAULTED equipment states and startup/shutdown sequencing;
individually observable flow/pump/trip permissives and immediate hard interlocks;
AUTO/MANUAL ownership and safe transfers; hysteretic/debounced advisory alarms; immutable
control observations; a complete start/load-step/interlock/reset/recovery/stop CLI scenario;
and deterministic unit/integration validation. All Phase 1 physics remains unchanged.
See docs/CONTROLS.md and ADR-0003 for acceptance evidence and limitations.

## Phase 3 — Industrial protocols — COMPLETED

Implemented a protocol-neutral typed/unique canonical tag registry and shared immutable
snapshot/request bridge; real browsable asyncua OPC UA hierarchy with stable NodeIds,
engineering units, source/server times, application/product identity and standard data-change
subscriptions; one real pymodbus P-101 VFD with a device-local input/discrete/holding map,
manual pump speed as the sole writable device value, no supervisory coils, and documented
scaling and exceptions. Writes route
only through existing Phase 2 requests, preserving all hard authority. Local live service,
real-client acceptance demonstration, cross-protocol and safety tests pass. See
PROTOCOLS.md and ADR-0004. Client acquisition belongs to Phase 4 below.

## Phase 4 — Edge gateway — COMPLETED

Implemented a read-only real OPC UA subscribing client (35 telemetry tags) and P-101
Modbus contiguous polling client; immutable normalized records with explicit units,
source/receive clocks and quality; independent source health and bounded reconnect;
fresh-session resubscription; bounded in-memory FIFO/drop counters and replay window;
and an async consumer contract. Real network tests and the full-stack demonstration
verify independent server interruption/recovery and unchanged command requests.
See EDGE_GATEWAY.md and ADR-0005. Durable downstream delivery belongs to Phase 5 below.

## Phase 5 — MQTT + persistence — COMPLETED

Implements telemetry-only MQTT 5/QoS 1 distribution with a canonical/source-suffix topic
namespace and unchanged edge JSON schema; typed PostgreSQL history, versioned migrations,
event-id replay protection and transactional MQTT outbox; independent sink retries/health,
bounded ingress loss accounting and history queries. TimescaleDB is not required at this
scale. Ingest/publication provenance is retained; operator-command audit is not invented.
Real PostgreSQL/Mosquitto acceptance, actual publisher-process restart and full-stack
Phase 1–5 sink recovery pass. See TELEMETRY_PIPELINE.md and ADR-0006.

## Phase 6 — Observability — COMPLETED

Implements four automatically provisioned read-only Grafana engineering dashboards over
existing PostgreSQL process history and real Prometheus service monitoring. Existing
edge/pipeline snapshots expose connectivity, reconnects, finite buffering/loss, progress,
backlog/age and commit/PUBACK timing through official Prometheus exposition. Quality,
signal age, source health and pipeline health remain distinct. A dedicated SELECT-only
Grafana login, low-cardinality metrics, versioned dashboard sources, checksum-pinned native
acceptance and Docker Compose make the environment reproducible. Real datasource queries,
independent source/sink outages, reader ACL denials and browser screenshots are required
in CI. Physics, controls, industrial authority and durable event identity are unchanged.
See OBSERVABILITY.md and ADR-0007.

## Phase 7 — Fault laboratory — COMPLETED

Merged in PR #8. Typed fault scenarios use the authoritative scan, effective model
conditions, measured-value projection and owned network services. Required CI verifies
physics/control, real infrastructure and browser evidence. See [FAULT_LABORATORY.md](docs/FAULT_LABORATORY.md).

## Phase 8 — Digital twin — COMPLETED

Merged in PR #9. Captures authoritative state, restores it across processes, and compares
bounded counterfactual futures with independent control and fault state.
See [DIGITAL_TWIN.md](docs/DIGITAL_TWIN.md).

## Phase 9 — AI investigator — COMPLETED

Merged in PR #10. Read-only investigation with typed evidence, historian and monitoring access, engineering
knowledge, and detached forecasts. See [AI_INVESTIGATOR.md](docs/AI_INVESTIGATOR.md).

## Phase 10 — Constrained AI operations — COMPLETED

Merged in PR #11. Local simulation operations with typed proposals, bounded setpoint authorization, exact
START/STOP approvals, synchronous Phase 3 submission and durable observation. See
[CONSTRAINED_AI_OPERATIONS.md](docs/CONSTRAINED_AI_OPERATIONS.md).

## Phase 11 — Integrated Operator Interface & Deployment Readiness — IN REVIEW

Private browser workstation over owner observations, historian and service metrics.
Includes detached lab and twin workflows, optional read-only investigator, Phase 10
export visualization, and a single-host Compose and EC2 runbook. See
[operator interface](docs/OPERATOR_INTERFACE.md) and [acceptance status](docs/ACCEPTANCE.md).

## Phase 12 — Hardware — PLANNED

Connect inexpensive physical sensors or edge hardware where doing so improves learning and demonstration value.

## Phase 13 — Portfolio certification — PLANNED

Create reproducible demonstrations covering normal operations, failures, recovery, communications partitions, agent diagnosis, safety enforcement, and bounded approved actions.
