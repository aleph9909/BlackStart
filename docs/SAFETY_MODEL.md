# Safety Model

## Phase 2 executable equipment authority

`PlantController.step` is the single final command path for controlled simulation.
No control path may energize CH-01 unless its hard permissives are all satisfied:
pump RUNNING, minimum proven flow, and no hard trip. Previous physical flow and the
resolved current pump-command flow must both meet 5 kg/s by default. This removes
capacity immediately during run intent when MANUAL reduces speed below minimum, even if prior flow is healthy.

Loss of pump/flow during chiller STARTING, RUNNING or STOPPING overrides AUTO, MANUAL, PID,
sequencing and operator requests; chiller capacity is zero in that same interval and
FAULTED latches. STOP/reset and subsequent START are required. MANUAL changes normal
command ownership and never bypasses hard interlocks. Startup/shutdown gates apply
in both modes. CHWS advisory alarms cannot grant or revoke safety authority.

During orderly STOP, sequencing temporarily owns the physical pump circulation command
through chiller shutdown and pump rundown. It holds the last applied pump command only
if the existing pump model resolves minimum required flow; otherwise it selects the
configured AUTO command as fallback. `pump_owner="SEQUENCE"` corresponds to this held
command, not the current MANUAL request. An atomic STOP plus `manual_pump=0` cannot
remove rundown flow. Actual loss of previous/current flow proof or pump availability
still trips CH-01 during STOPPING; shutdown is never an interlock bypass.

These invariants are implemented, tested and recorded in ADR-0003. Physical heat-transfer
limits remain independent equipment equations. Phase 3 adds only the request-facing
protocol boundary below. There is no AI, operator UI, real PLC policy engine or external
actuation service. See CONTROLS.md for
exact proof, timing, reset and alarm semantics.

## Architectural invariants

1. AI reasoning is never equivalent to command authority.
2. Commands must eventually pass deterministic policy checks outside the LLM.
3. Safety limits must be enforced outside the LLM.
4. Communications failure must not imply healthy equipment.
5. Missing telemetry must be represented as unknown/stale rather than guessed.
6. Operator overrides must be observable.
7. Manual and automatic authority must remain distinguishable.
8. Counterfactual simulation must never mutate live plant state.
9. Historical telemetry must not be rewritten to agree with a diagnosis.
10. Fault injection must remain distinguishable from naturally simulated conditions.
11. A successful network write is not proof of physical completion.
12. Commanded state and observed state must remain distinct.
13. An AI agent must never be able to modify the policy that defines its own authority.

## Planned authority levels

Future phases may implement observe, diagnose, recommend, bounded deterministic actuation, and human-approved actuation. Disabling safety interlocks, bypassing hard limits, and modifying the authority policy itself must remain forbidden to an AI agent. These levels are documentation only until implemented and tested.

## Phase 3 external request boundary

Real OPC UA and Modbus clients may write only selected existing Phase 2 request fields.
Validation and atomic pending-request replacement grant no physical authority. At the
next scan `PlantController.step` still owns mode selection, sequencing, hard limits,
permissives, immediate interlocks, trip latch and shutdown command retention. MANUAL
requests never bypass them; accepted reset still needs STOP and a later START.

Telemetry, equipment state, alarms, permissives and interlocks are read-only. UA access
metadata and an explicit write allowlist reject physical writes; Modbus offers no
writable telemetry aliases. Both adapters import the canonical bridge, not physics.
Real network acceptance proves low-speed MANUAL startup prevention, same-scan flow-loss
trip with zero applied capacity/actual cooling, latched fault, rejected reset while run
is true and safe STOP pump retention. Cross-protocol tests prove one underlying truth.

Default endpoints bind loopback; anonymous plaintext development protocols do not claim
production PKI, authentication or OT deployment controls. No browser/LLM write integration,
AI policy or fault laboratory is implemented. Phase 4 read-only acquisition is described below. See PROTOCOLS.md.

Supervisory run/stop, reset, mode, setpoint and chiller intent are OPC UA-facing. P-101
Modbus can request only manual pump speed; its former plant RUN/reset coils and chiller
permissive input are removed. Cross-protocol acceptance combines OPC UA supervisory
intent with Modbus low/healthy/zero pump-speed requests; startup prevention, same-scan
trip, latch and OPC UA reset/restart still pass through unchanged Phase 2 authority.
Server-side snapshot materialization enables ordinary OPC UA subscriptions without
adding command authority or a Phase 4 gateway. Notification quality/source times retain
canonical semantics; server timestamps remain wall UTC. Security posture is unchanged.

## Phase 4 read-only acquisition

The edge gateway has no operator request or plant command API. Sources use only real
UA subscriptions and Modbus FC2/FC4 reads. They import no runtime, server adapters,
controller or physics implementation; static tag/map/identity contracts carry no authority.
The full-stack demo supplies run intent from its independent driver before acquisition.

Real acceptance proves all six pending request fields unchanged while both sources
acquire telemetry, and records Modbus PDUs to reject write-function use. An architectural
test supplements this with forbidden imports/write calls. Existing Phase 3 network safety
tests still prove final command gating. Edge quality/reconnect/buffering cannot alter
permissives, equipment state, alarm state, commands or the simulation clock. Missing
observations are explicit quality failures, never fabricated good values. See EDGE_GATEWAY.md.

## Phase 5 telemetry and audit boundary

The telemetry package consumes normalized edge records only. It has no industrial
acquisition imports, controller/runtime access, MQTT subscriptions, command namespace,
command handler or plant write API. The service starts clients and cannot grant plant
authority. A separate acceptance driver supplies operator intent before acquisition;
the real full-stack test verifies all six pending request fields remain unchanged.
An architectural check prohibits bypass imports and industrial writes/command subscription.

Typed PostgreSQL history preserves bad/unavailable/communication-error observations,
native/receive clocks and protocol provenance. MQTT quality never becomes a control
signal. Sink outage, replay, drop accounting and persistence recovery cannot change
equipment, alarms/interlocks, sequencing, dt or final command authority. Existing
Phase 0–4 control/protocol/safety acceptance remains required.

History records observations and ingestion/publication provenance. It does not invent
an authenticated actor, accepted operator command or proof of physical completion.
Phase 3 operator requests still lack durable command audit; applied mode/command tags
are observations. No tamper-evident audit, production authentication/TLS/PKI or AI command
path is claimed. See TELEMETRY_PIPELINE.md and ADR-0006.


## Phase 6 visualization boundary

Grafana uses a dedicated SELECT-only telemetry login, with no outbox/metadata grants or
history/control/admin write authority. Provisioned standard dashboards use Viewer access
and contain no command buttons, industrial write paths or MQTT command publication.
Prometheus and the embedded exporter observe existing health only; they do not create
another acquisition client or obtain the runtime. Process values stay in typed history.

Missing/failed safety observations show UNKNOWN rather than healthy, and permissive
truth has the opposite healthy polarity from active interlocks/alarms. Signal age,
protocol health and sink health remain distinct. Timing-observer failures are counted
and isolated from commit/PUBACK/mark progression. Monitoring failure cannot grant
physical authority or change hard permissives, interlocks, mode, dt or final commands.

The native real-stack acceptance proves actual reader ACL denials with the read-only
transaction default removed, unchanged operator intent through four independent outages,
and actual bad numeric/safety states through Grafana datasource queries. Only the
independent demonstration driver supplies scripted operator intent using existing
interfaces. See OBSERVABILITY.md and ADR-0007; no acknowledgment or authenticated
command-audit functionality is claimed.

## Phase 7 experiment safety authority

The lab can change physical capability through configuration and submit validated
operator requests. The existing controller still owns every final command. The chiller
trip latch remains after physical flow recovers. Operator STOP/reset and subsequent START
remain required. The reporting callback cannot supply permissives or modify commands.

## Phase 8 branch authority

Each hypothetical future has its own request bridge and the existing controller.
Shared hydraulic proof, same-scan trips, latches and reset/start sequencing remain
authoritative. The forecast API consumes a detached checkpoint and declarative inputs.

See the [digital twin guide](DIGITAL_TWIN.md).

## Phase 9 diagnostic authority

The investigator has fixed read-only tools and no live equipment command path. Model and
retrieved text can only produce reports, issue approved queries or request an isolated
Phase 8 branch. Phase 2 remains the authority for final commands and hard interlocks.
See [AI_INVESTIGATOR.md](AI_INVESTIGATOR.md).

## Phase 10 supervisory policy

Deterministic preflight gates Phase 3 requests. The original controller still proves
flow across the previous interval and the resolved current command, removes cooling
on loss of circulation and latches CH-01 FAULTED. Gateway disable revokes submission
authority. It issues no physical command. See [Phase 10](CONSTRAINED_AI_OPERATIONS.md).
