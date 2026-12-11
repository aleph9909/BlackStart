# AGENTS.md

Permanent engineering instructions for contributors and coding agents working on BlackStart.

## Repository truth

- Executable source and tests outrank stale prose.
- `CONTEXT.md` is the canonical description of what exists **now**.
- Before substantive implementation, review, or PR work, read the current branch's
  `CONTEXT.md` in full, including its engineering operating principles and PR review contract.
- For PR work, reconstruct context from the PR head and actual diff; do not rely on the
  base branch's phase description when the PR intentionally changes system truth.
- In implementation summaries and reviews, name only the principles that materially changed
  a design/review decision and state that concrete consequence; principle name-dropping is not evidence.
- `ROADMAP.md` is for future milestones; planned functionality must never be described as implemented.
- Update `CONTEXT.md` whenever implementation materially changes system truth.
- Update `docs/ARCHITECTURE.md` when boundaries or authoritative runtime paths change.
- Add or update an ADR in `docs/DECISIONS/` for meaningful architectural decisions.
- Update `ROADMAP.md` when phase or milestone status changes.

## Current physical and control invariants

- Python 3.12+ is the implementation language.
- Physical quantities use SI internally (K, W, J, kg, m, s, Pa); presentation performs explicit conversions.
- Physics is deterministic for identical initial state, inputs, configuration, and timestep.
- Physics does not read wall-clock time; time enters through the simulation clock.
- Control logic is separate from plant physics.
- The Phase 0 controller produces a normalized command in `[0.0, 1.0]` and additionally respects its configured hard minimum and maximum.
- Pump speed and chiller capacity are separate typed physical inputs.
- `PlantState` holds only instantaneous supply/return temperatures. Interval equipment observations live separately in `StepResult`.
- Simulation samples explicitly identify interval start/end times; observation calculations use the previous state.
- Hydraulic system resistance/fluid properties belong to `HydraulicLoopConfig`, not intrinsic `PumpConfig`.
- The chiller leaving-temperature envelope limits active cooling and is not a plant-wide state-validity rule. Already-colder inlet water passes without invented heating.
- Euler steps must satisfy the documented flow-dependent passive-mixing bound.
- Commanded state and observed process state are distinct.
- No protocol, telemetry pipeline, digital twin, AI authority, or frontend capability may be claimed until it exists in source and tests.

- `PlantController.step` is the single final physical-command path for controlled runs.
- No control path may energize the chiller unless every hard permissive is satisfied.
- MANUAL changes normal ownership and never bypasses hard interlocks.
- Flow proof includes preceding physical flow and the resolved current pump command;
  do not reintroduce a same-scan manual speed-loss authority gap.
- Control state, mode, operator intent and physical commands are separate immutable types.
- Control sample time equals simulation dt; timers use simulated seconds, never wall time.
- Shutdown sequencing owns real pump speed through chiller shutdown and pump rundown;
  revalidate retained command flow and preserve hard interlocks during STOPPING.
- Chiller trips latch; STOP/reset and a subsequent START are required for recovery.
- Alarm annunciation is separate from immediate safety authority.

## Phase 3 protocol invariants

- `packages/protocols/tags.py` is canonical; nodes/registers are presentations, not truth.
- Adapters consume one `ProtocolRuntime`, never physics internals or each other.
- Only existing `PlantControlRequest` fields may be written; never final commands,
  observations, dynamic state, equipment/alarm/permissive/interlock state.
- Network success means accepted intent, not physical completion. Preserve request,
  PID output, final command, observed state and actual owner as distinct signals.
- Native scalar types, explicit units/conversions, access and unique identities are mandatory.
- Source timestamps retain simulated start/end semantics; server wall time is separate.
- Missing model values are UNAVAILABLE, never fabricated zero. Server availability and edge quality are distinct layers.
- Live scans do not await; wall pacing belongs only in orchestration. Keep short bridge locks
  synchronous and snapshots immutable. Multi-value request updates validate before mutation.
- Default binds stay loopback. Development anonymous/plaintext endpoints are not production OT security.
- Keep complete tag/register contracts in PROTOCOLS.md; exercise real localhost clients and safety.
- Materialize completed canonical snapshots into OPC UA DataValues using server-side writes
  so standard monitored-item subscriptions work; preserve simulation source time and quality.
- Keep P-101 Modbus device-local: telemetry/status and manual speed only, no plant RUN/reset coils.
- Keep ApplicationUri/ProductUri distinct from the information-model namespace URI.

## Phase 4 edge invariants

- Acquisition is strictly read-only: no protocol write operations or control request mutation.
- Edge sources cross real network interfaces; import only data-only tag/map/identity contracts,
  never ProtocolRuntime, server adapters, controls, physics or simulator services.
- Subscribe to read-only UA telemetry; poll P-101 in contiguous FC4/FC2 batches.
- Preserve UA simulation-epoch source time separately from server/observed UTC. Modbus
  has no native source time; keep it null rather than bypassing the protocol.
- Normalize status and validate native scalars; failed/unavailable acquisition never becomes GOOD zero.
- Sources own independent health/reconnect lifecycle; fresh UA sessions rebuild monitored items.
- Keep output FIFO and dedupe memory bounded, with visible drop/duplicate/eviction counters.
- Retain distinct protocol observations and legitimate repeated values at new observation times.
- Gateway output is an async normalized-record boundary; Phase 5 transport/persistence
  must consume it without acquisition internals or command authority.
- Document the record schema, clocks, quality, retry and replay limits in EDGE_GATEWAY.md.

## Phase 5 telemetry invariants

- Consume Phase 4 TelemetryRecord through its async interface; never bypass acquisition.
- MQTT is telemetry-only, with no subscriptions/command ingestion or plant write path.
- Reuse schema v1, canonical identities, types/units/classification, quality and source/observed clocks.
- Atomically commit typed telemetry and outbox intent before MQTT publication; mark only after QoS 1 acknowledgement.
- Preserve event_id replay idempotency: new gateway runs use UUID-scoped identity v2; legacy records retain v1 verification. Never claim end-to-end exactly-once.
- Keep ingress bounded/drop-counted. PostgreSQL commit is the durability boundary; DB outages beyond memory capacity lose records explicitly.
- Retry only transient infrastructure failures; schema/auth/data/programming errors must surface.
- Use real PostgreSQL/Mosquitto acceptance, including restart/outage/rollback, and package versioned SQL migrations.
- Keep operation authorization and audit outside the telemetry pipeline.

## Phase 6 observability invariants

- Grafana is read-only: dedicated SELECT-only telemetry role, no plant/control/history writes.
- PostgreSQL owns process history; Prometheus owns service monitoring, never a second tag store.
- Instrument existing same-process edge/pipeline instances; no duplicate industrial acquisition.
- Use observed wall UTC for trends/latency; synthetic UA source epoch is never calendar time.
- Signal age, source/session health, sink health and processing latency remain distinct.
- Include failed observations as gaps/UNKNOWN; never replace latest bad data with older GOOD.
- Label held-setting/state presentation and never persist inferred chart points as observations.
- Keep labels bounded; never use endpoints, UUIDs, event IDs, messages or timestamps as labels.
- SQL stays outside scrapes; unknown backlog/age is NaN, not a false zero.
- Timing observer failure is counted and isolated from commit/PUBACK/mark progression.
- Provision real dashboards/datasources and validate every target through real Grafana in CI.
- Require real Prometheus, Grafana, PostgreSQL, Mosquitto and browser screenshots for acceptance.

## Phase 7 experiment invariants

- Apply physical configuration before proof and use the same operating point in physics.
- Carry plant inventories, PID state and trip latches through fault clearing.
- Fault only the canonical temperature presentations. Keep trusted physical inputs unchanged.
- Route operator scenarios through validated requests. Separate fault truth from telemetry.
- Interrupt lab-owned resources only. Record scheduled versus actual network timing.
- Keep required Phase 7 full-stack evidence and browser rendering in real infrastructure CI.

## Phase 8 checkpoint and fork invariants

- The owner captures at a complete scan boundary and exports explicit frozen state.
- Restore all branch authority from the detached checkpoint and use the same controlled scan.
- Keep branch execution free of transport and historian dependencies.
- Reject unsupported fault context and incompatible checkpoints explicitly.
- Require exact uninterrupted and cross-process replay before claiming fidelity.

## Engineering conventions

Prefer small explicit modules, typed interfaces and dataclasses for important domain state, dependency injection where it materially improves testability, deterministic tests, documented invariants, and named engineering constants.

Avoid giant god classes, implicit global state, hidden controller behavior inside physics, random numbers masquerading as plant simulation, silent exception swallowing, speculative frameworks, premature microservices, and empty directories whose only purpose is to resemble a future architecture diagram.

## Safety rules

- AI reasoning never implies command authority.
- Deterministic policy checks must eventually sit outside any LLM.
- Never create a path that lets an LLM or browser directly write to simulated PLC/OPC/Modbus interfaces.
- Missing telemetry must eventually be represented as unknown/stale, never guessed.
- Counterfactual simulations must not mutate live state.
- Do not implement later-phase actuation or approval semantics early merely to create a demo.

## Dependency policy

- Keep runtime dependencies minimal.
- Prefer the Python standard library when it is sufficient and clear.
- Add maintained third-party libraries only for a concrete implemented requirement.
- Do not add OPC UA, Modbus, MQTT, database, web, or LLM libraries before the phase that uses them.

## Required local commands

Install development tools:

```bash
python -m pip install -e ".[dev]"
```

Run the simulation:

```bash
python -m services.simulator
```

Run all required quality gates before work is considered complete:

```bash
ruff check .
mypy packages services
pytest
```

If implementation changes behavior, add or update tests before declaring the change complete.

## Phase 9 investigator invariants

- Keep tool dispatch fixed and separate from every live command interface.
- Preserve source time, observed UTC, quality and run identity. Unavailable history or
  metrics never establish a physical state.
- Use a dedicated view-only historian role. Keep the Phase 7 answer key out of diagnosis.
- Require operator-approved detached checkpoints and validate observed versus simulated citations.
- Keep credential-gated model acceptance distinct from required scripted CI.

## Phase 10 operating authority

- Keep recommendation generation separate from operator authentication, deterministic
  policy and command submission.
- The local owner alone submits authorized Phase 3 requests, using coherent completed
  scans and an expected request revision. Phase 2 retains final command authority.
- Keep bounded authority opt-in and START/STOP approvals exact and single use. Keep
  reset, MANUAL and hardware actuation outside the Phase 10 vocabulary.
- Reserve one durable attempt per proposal and reconcile ambiguous outcomes without
  replay. Verify controller application separately from physical achievement.

## Phase 11 workstation invariants

- Keep the browser and workstation backend out of the primary plant request path.
- Source the overview from a completed owner scan. Preserve simulation timing, quality,
  observation age, publication freshness and transport/service health as separate facts.
- Give history readers the narrow Phase 9 view and keep database queries bounded.
- Isolate fault executions and twin forecasts. Keep job, owner and acquisition identities distinct.
- Read only atomic Phase 10 audit exports. Keep its original ledger and socket out of browser mounts.
- Default to host loopback and leave industrial, broker and historian ports unpublished.
- Run the Compose restart/browser tests and retain actual screenshots for interface changes.
