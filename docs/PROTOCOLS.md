# Phase 3 industrial protocol boundary

## Scope and dependencies

BlackStart exposes one deterministic controlled plant through real OPC UA and Modbus TCP
servers. `packages/protocols/tags.py` owns protocol-neutral `TagDefinition`, `TagValue`,
access, scalar type, engineering units, source, classification, timing and quality.
The registry rejects duplicate names. No UA node or Modbus register owns canonical truth.
`ProtocolRuntime` projects the two components of `ControlledSample` and stores an immutable
snapshot plus one pending immutable `PlantControlRequest`. Adapters import no physics,
no simulator service, and do not import each other.

Required runtime dependencies, tested on Python 3.12:

- **asyncua >=2.0.1,<2.1**: maintained asyncio OPC UA client/server with scalar types,
  browsable objects, namespace registration and native status codes. The narrow minor
  range protects the attribute-service extension used for per-item write rejection.
  [Project and compatibility](https://github.com/FreeOpcUa/opcua-asyncio),
  [server API](https://opcua-asyncio.readthedocs.io/en/latest/api/asyncua.server.html).
- **pymodbus >=3.13.1,<3.14**: maintained real TCP stack, async client/server and external
  async datastore interface. The narrow minor range protects its evolving context API.
  `PumpContext` supplies `async_getValues`/`async_setValues`; it has no register-memory
  mirror or deprecated synchronous get/setValues path. The stock context constructor
  is intentionally not used: this is an external context, not a SimDevice memory store.
  [Project and compatibility](https://github.com/pymodbus-dev/pymodbus),
  [versioned server API](https://pymodbus.readthedocs.io/en/v3.13.0/source/server.html).

No unrelated direct runtime dependency is added. asyncua brings its own transport/crypto
support dependencies; BlackStart does not enable a database or historian.

## Run and demonstration

```bash
python -m pip install -e ".[dev]"
python -m services.industrial_protocols
# Alternate ports / accelerated orchestration; physics still uses 1 simulated second:
python -m services.industrial_protocols --opcua-port 4841 --modbus-port 1503 --pace-s 0.1
# Bounded startup/shutdown smoke run:
python -m services.industrial_protocols --steps 3 --pace-s 0.01
```

The plant initially requests STOP. Clients must request run. The external heat load is
fixed at the existing 300 kW default; load is not a protocol write. The service validates
the Euler bound at full pump speed before starting, because a later MANUAL write can
select any valid speed. PID sample time equals simulation dt. Wall-clock sleep occurs
only in orchestration; late scans run the same deterministic step, without catch-up
integration, variable dt, or changing physics to read wall time. Ctrl-C cancels the loop
and closes both listeners. Optional `--steps` ends normally.

With the normal service stopped (the demo binds its own servers), run:

```bash
python -m services.industrial_protocols.demo
# Or choose unoccupied ports:
python -m services.industrial_protocols.demo --opcua-port 4841 --modbus-port 1503
```

This launches the same plant/control composition and both servers with 1 s simulation
steps paced at 0.005 wall seconds per scan. Real clients connect, subscribe to CHWS data
changes, start through OPC UA supervisory intent, read OPC UA values and P-101 registers,
and change CHWS setpoint 7→8 °C,
wait for PID/thermal response, reject a read-only write, and request MANUAL capacity with
zero pump speed. Phase 2 latches FAULTED and applies zero cooling. Both clients observe
the response. Expected representative output: CHWS about 6.986 °C before the change,
about 8.005 °C afterward; pump raw values `[1600, 1280, 12557, 8000, 2, 0]` in AUTO.
Exact displayed values vary slightly with the scan at which a network write arrives.
The demo also proves evolving subscription values/source times and rejected Modbus coil
access. Its client reads and subscription are bounded acceptance probes, not a Phase 4 gateway.

## Request acceptance, ownership and concurrency

The **only** writable canonical tags are `request.run`, `request.reset`, `request.mode`,
`control.chws.setpoint`, `pump.p101.manual_request`, `chiller.ch01.manual_request`.

Writes validate exact scalar types (Double excludes Boolean/integer/array), finite values,
and explicit ranges. Mode accepts exactly `AUTO` or `MANUAL`. Temperature setpoint accepts
4–20 °C (an external interface envelope, not a new physical safety trip). Both manual
requests accept 0–100 %. Conversion produces typed SI `PlantControlRequest` fields.
Manual requests may be stored in AUTO, but AUTO retains normal authority. Reset is a
one-scan pulse consumed by the next control scan; repeating it requires another write.
STOP is still required for reset and a subsequent START for recovery. A reset accepted
while run is true is consumed without clearing the Phase 2 fault latch.

A successful write means **request accepted**, not physical completion. Read back the
request to inspect intent, and read final command/equipment state/owner/permissives to
inspect the result. Applied mode and PID setpoint remain separate from pending requests.
Alarms, interlocks, equipment states, and physical temperatures/flow/head/cooling are
never writable. There is no direct actuator writer inside an adapter or tag setter.

All live I/O and simulation run in one asyncio event loop. A scan captures a request,
executes unchanged `PlantController.step`, holds its final `PlantInputs` through unchanged
physics, then publishes a completed snapshot, with no await inside that scan. A short
`RLock` protects snapshot replacement, request replacement and reset consumption; locked
sections never await. Immutable returned snapshots remain stable for their readers.
Each Modbus read and each UA multi-read sees a coherent snapshot in this orchestration.
Two separate network transactions may naturally span scans; there is no distributed
cross-protocol transaction or claim of simultaneous reads over separate connections.

Each write atomically replaces the pending request after validating all supplied fields.
P-101 Modbus writes only the single manual-speed register. OPC UA WriteValues are processed
in order with a
separate result per item (UA allows partial success); they do not promise a multi-node
transaction. Concurrent clients use arrival order/last accepted write per field. Existing
unchanged fields are preserved, so cross-protocol writes cannot lose unrelated fields.
There is no new owner arbitration, persistent queue, reconnect replay, or write buffer.
Given the same request sequence applied at the same scan boundaries, evolution exactly
matches the Phase 2 controlled runner; wall-clock arrival order itself is not deterministic.

## Time and minimal quality

Each `TagValue` includes numeric simulation seconds and GOOD or UNAVAILABLE quality.
The complete table below states each tag's timestamp basis:

- **interval start**: controls, final held commands and algebraic equipment observations
  describe `[start,end)`, calculated using previous temperatures/prior flow as in Phase 2.
- **interval end**: resulting inventory temperatures and latest completed simulation time.
- **request acceptance boundary**: latest completed simulation boundary when that field's
  write was accepted (zero before the first sample); retained until the next accepted write.
  Defaults are valid requests at simulation zero. Reset consumes to false at the next scan.

Before a sample exists, telemetry is UNAVAILABLE with no fabricated numerical value.
Evaporator leaving temperature is also UNAVAILABLE at zero flow because no stream exists.
All existing available model outputs are GOOD. This is model availability, not certified
sensor health, stale detection, communications failure quality or Phase 4 normalization.

OPC UA `SourceTimestamp` encodes simulation seconds as **2000-01-01T00:00:00Z + sim seconds**.
This fixed synthetic epoch is not the physical UTC time of a measurement. `ServerTimestamp`
is UTC wall time of address-space publication for notifications, or of the protocol read
for the canonical read-through view. Neither server timestamp is simulation time. The explicit `system.simulation_time` remains
available in seconds. Client-provided timestamps/status cannot replace plant source truth.
Modbus has no standard per-register source timestamps or quality; it serves the latest
same snapshot. Unavailable/unrepresentable numeric/status reads return device failure
exception 04. No fake timestamp registers, stale values or silent saturation are added.

## OPC UA namespace and hierarchy

Default endpoint: **opc.tcp://127.0.0.1:4840/blackstart/**.
ApplicationUri: **urn:blackstart:server**, identifying the OPC UA server application.
ProductUri: **urn:blackstart**, identifying the BlackStart product. ApplicationType is Server.
Namespace URI: **urn:blackstart:industrial**, identifying the BlackStart information model,
not the application instance. Discover its numeric namespace index from the server;
namespace URI plus identifier is the durable node identity. These URIs remain stable.

Variable NodeIds are `ns=<discovered index>;s=<canonical name>`. Object NodeIds are
`ns=<index>;s=object/BlackStart/<object path>`; root is `object/BlackStart`.
EngineeringUnits property identifiers append `/EngineeringUnits` to the canonical name.
BrowseNames of variable leaves are their canonical names in the project namespace.
They and their identifiers are deterministic across startups, never random counters.

```text
Objects / BlackStart
  Plant / ChilledWaterLoop
    Supply                  plant.chws.temperature
    Return                  plant.chwr.temperature
    [loop]                  plant.heat_load
  Equipment
    Pump_P101               pump.p101.*
    Chiller_CH01            chiller.ch01.*
  Controls
    CHWS_Temperature_Control control.chws.*, request.*
  Safety
    Permissives             permissive.*
    Interlocks              interlock.*
    Alarms                  alarm.*
  System / Simulation       system.simulation_time
```

Numeric variables are UA Double; Boolean and String variables use their native UA types.
Numeric variables have EUInformation properties with the table's exact display symbol.
The project-specific unit namespace uses UnitId 0; no UN/CEFACT numeric identifier is
claimed. Internal physics stays SI: °C=K−273.15, kW=W/1000, kPa=Pa/1000,
percent=fraction×100. Temperature differences stay K; flow, head and seconds are unchanged.
P/I/D contributions are signed percent contributions and can exceed the final 0–100 %
command envelope; they are not clamped telemetry.

## Complete canonical / OPC UA tag table

All tags appear as OPC UA variables. R means read-only, RW means request-facing read/write.
Source paths are relative to the `physical`, `control` components of `ControlledSample`,
or to the pending `request`. Enum sources expose `.value`. Unit `1` means dimensionless.
Quality for every row follows the availability rules above (requests always GOOD).

| Canonical name / string NodeId | Meaning | UA type | Unit | Access | Source / target | Classification | Simulation timestamp |
|---|---|---|---|---|---|---|---|
| `system.simulation_time` | Latest completed interval boundary | Double | s | R | `physical.end_time_s` | clock | interval end |
| `plant.chws.temperature` | Mixed supply inventory temperature | Double | °C | R | `physical.transition.next_state.supply_temperature_k` | dynamic state | interval end |
| `plant.chwr.temperature` | Mixed return inventory temperature | Double | °C | R | `physical.transition.next_state.return_temperature_k` | dynamic state | interval end |
| `plant.heat_load` | External load held during interval | Double | kW | R | `physical.transition.inputs.heat_load_w` | physical input | interval start |
| `pump.p101.command` | Final applied speed fraction *100 | Double | % | R | `control.inputs.pump_command.value` | final physical command | interval start |
| `pump.p101.flow` | Interval algebraic mass flow | Double | kg/s | R | `physical.transition.observations.pump.water_flow_kg_s` | equipment observation | interval start |
| `pump.p101.head` | Interval differential head | Double | m | R | `physical.transition.observations.pump.head_m` | equipment observation | interval start |
| `pump.p101.differential_pressure` | Interval differential pressure | Double | kPa | R | `physical.transition.observations.pump.differential_pressure_pa` | equipment observation | interval start |
| `pump.p101.state` | OFF/STARTING/RUNNING/STOPPING/FAULTED | String | 1 | R | `control.state.pump.state` | equipment state | interval start |
| `pump.p101.owner` | Actual command owner | String | 1 | R | `control.pump_owner` | ownership | interval start |
| `pump.p101.run_requested` | Sequence-derived pump run request | Boolean | 1 | R | `control.pump_run_requested` | derived request | interval start |
| `chiller.ch01.command` | Final gated capacity fraction *100 | Double | % | R | `control.inputs.chiller_command.value` | final physical command | interval start |
| `chiller.ch01.requested_cooling` | Applied command * rated capacity | Double | kW | R | `physical.transition.observations.chiller.requested_cooling_power_w` | equipment observation | interval start |
| `chiller.ch01.actual_cooling` | Flow/temperature-limited heat removal | Double | kW | R | `physical.transition.observations.chiller.cooling_power_w` | equipment observation | interval start |
| `chiller.ch01.leaving_temperature` | Evaporator outlet; unavailable at zero flow | Double | °C | R | `physical.transition.observations.chiller.leaving_temperature_k` | equipment observation | interval start |
| `chiller.ch01.state` | OFF/STARTING/RUNNING/STOPPING/FAULTED | String | 1 | R | `control.state.chiller.state` | equipment state | interval start |
| `chiller.ch01.owner` | Actual command owner | String | 1 | R | `control.chiller_owner` | ownership | interval start |
| `chiller.ch01.run_requested` | Sequence-derived chiller run request | Boolean | 1 | R | `control.chiller_run_requested` | derived request | interval start |
| `control.chws.process_variable` | Supply temperature used by this PID scan | Double | °C | R | `control.pid.process_variable` | controller observation | interval start |
| `control.chws.applied_setpoint` | Setpoint used by this PID scan | Double | °C | R | `control.pid.setpoint` | applied setpoint | interval start |
| `control.chws.error` | PID PV minus setpoint | Double | K | R | `control.pid.error` | controller observation | interval start |
| `control.chws.output` | PID output; distinct from final command | Double | % | R | `control.pid.output` | controller output | interval start |
| `control.chws.p_term` | Signed proportional contribution *100 | Double | % | R | `control.pid.p_term` | controller observation | interval start |
| `control.chws.i_term` | Signed integral contribution *100 | Double | % | R | `control.pid.i_term` | controller observation | interval start |
| `control.chws.d_term` | Signed derivative contribution *100 | Double | % | R | `control.pid.d_term` | controller observation | interval start |
| `control.chws.mode` | Applied scan mode AUTO/MANUAL | String | 1 | R | `control.state.mode` | ownership | interval start |
| `request.run` | Supervisory run intent (not pump running feedback) | Boolean | 1 | RW | `request.run` | operator request | request acceptance boundary |
| `request.reset` | One-scan reset pulse; STOP still required by Phase 2 | Boolean | 1 | RW | `request.reset` | operator request | request acceptance boundary |
| `request.mode` | Requested AUTO/MANUAL normal ownership | String | 1 | RW | `request.mode` | operator request | request acceptance boundary |
| `control.chws.setpoint` | Requested CHWS setpoint; valid 4-20 °C | Double | °C | RW | `request.setpoint_k` | setpoint request | request acceptance boundary |
| `pump.p101.manual_request` | Stored manual speed request; valid 0-100 % | Double | % | RW | `request.manual_pump.value` | operator request | request acceptance boundary |
| `chiller.ch01.manual_request` | Stored manual capacity request; valid 0-100 % | Double | % | RW | `request.manual_chiller.value` | operator request | request acceptance boundary |
| `permissive.chiller.pump_running` | Pump state RUNNING proof | Boolean | 1 | R | `control.permissives.pump_running` | permissive state | interval start |
| `permissive.chiller.minimum_flow` | Previous and resolved current flow proof | Boolean | 1 | R | `control.permissives.minimum_flow` | permissive state | interval start |
| `permissive.chiller.no_hard_trip` | No current or latched hard trip | Boolean | 1 | R | `control.permissives.no_hard_trip` | permissive state | interval start |
| `interlock.chiller.loss_of_flow` | Operating chiller lost proven flow | Boolean | 1 | R | `control.interlocks.loss_of_flow` | interlock state | interval start |
| `interlock.chiller.pump_unavailable` | Operating chiller lost pump RUNNING | Boolean | 1 | R | `control.interlocks.pump_unavailable` | interlock state | interval start |
| `alarm.chws_high` | CHWS_HIGH annunciated active state | Boolean | 1 | R | `control.state.high_alarm.active` | alarm state | interval start |
| `alarm.chws_low` | CHWS_LOW annunciated active state | Boolean | 1 | R | `control.state.low_alarm.active` | alarm state | interval start |
| `alarm.loss_of_flow` | LOSS_OF_FLOW annunciated active state | Boolean | 1 | R | `control.state.flow_alarm.active` | alarm state | interval start |
| `alarm.chiller_tripped` | CHILLER_TRIPPED annunciated active state | Boolean | 1 | R | `control.state.trip_alarm.active` | alarm state | interval start |

## OPC UA rejected writes and development security

Telemetry has read-only AccessLevel/UserAccessLevel. The attribute service additionally
restricts all remote writes to the six request values, including rejecting attempts to
change AccessLevel, metadata, or other attributes. Only the internal server session has
admin authority; remote admin and username/certificate identity tokens are disabled.
The server supports anonymous NoSecurity for this learning environment.

Invalid type/array → `BadTypeMismatch`; out-of-range/nonfinite/invalid mode →
`BadOutOfRange`; read-only/metadata write → `BadUserAccessDenied`; index-range write →
`BadIndexRangeInvalid`; a bad client quality status → `BadWriteNotSupported`.
Validation returns a status for each write item without mutating a rejected request.
Client timestamps on valid requests are ignored in favor of the simulation boundary.
Both ordinary reads and materialized DataValues map GOOD to Good and UNAVAILABLE to
BadNoData with Null value; the node's declared DataType remains its documented scalar type.

## OPC UA data-change subscriptions

The Phase 3 server supports standard OPC UA monitored items and data-change subscriptions.
After each synchronous control/physics scan completes `ProtocolRuntime.publish()`, the
live orchestration passes one immutable canonical snapshot to
`OpcUaServer.publish_snapshot(snapshot)`. The adapter uses asyncua's documented
`Server.write_attribute_value` API to store a full DataValue (Value, StatusCode,
SourceTimestamp, ServerTimestamp) and invoke the library's normal data-change callbacks.
Startup also materializes the initial snapshot, including unavailable telemetry.
There is no client polling in this adapter or independent OPC UA model.

Canonical read callbacks are retained so ordinary reads, particularly pending requests
accepted through either protocol between scans, remain fresh. asyncua's address-space
write clears a read callback, so the adapter restores it after each server-side write.
Subscriptions are driven by the materialized writes, not by those read callbacks. The
service has one presentation publisher and awaits it before advancing another scan;
control/physics and canonical publication still have no await. Manual callers advancing
`IndustrialSimulation.step()` must explicitly publish the completed snapshot if they
want monitored-item notifications; `run_service` and the demo wire this path directly.

The library's standard default trigger is StatusValue: changes in value or quality
notify; advancing timestamps alone need not notify a constant flow. Initial notifications
and BAD-to-GOOD transitions preserve model availability. Notifications carry the same
canonical value, quality and synthetic simulation-source timestamp as reads. Subscription
publication interval, monitored-item queue and client timing can group or discard samples
according to normal OPC UA behavior; Phase 3 does not promise delivery of every scan or
atomic multi-node notification batches. Pending request changes notify on the next scan's
presentation; ordinary reads can observe acceptance immediately. Reset still consumes in
one scan. Server timestamps are wall UTC, independent of simulation time.

The real-client subscription test monitors CHWS, pump flow, evaporator outlet and manual
pump request, verifies evolving values, BAD-to-GOOD quality, interval-end/start and
request-acceptance source times, and unsubscribes/deletes/disconnects cleanly. The live
demo also receives hundreds of CHWS notifications. Phase 4 will build the subscribing
edge gateway/client, not retrofit subscription capability into this server. Reconnect,
resubscription, durable queues, normalization, duplicate handling and buffering remain deferred.

Loopback is the default for both protocols; ports and bind host are configurable.
This is a **development/learning server**, not production industrial security. It does
not implement PKI lifecycle, certificate trust management, user authentication, OT
segmentation, firewall policy or production security policies. Modbus is plaintext and
unauthenticated. Choosing a non-loopback bind requires deployment controls outside this
phase. There is no AI or browser/LLM write integration.

## Modbus device and complete map

Device: **BlackStart P-101 simulated VFD / pump controller**, product code `P101`,
unit/device ID **1**, default **127.0.0.1:1502**. FC43 device identification exposes this
identity. Other device IDs return gateway target failed to respond (0B); broadcast is
disabled. This is a P-101-only field-device view. Its sole writable value is the stored
manual pump speed request; it has no plant RUN/reset authority, local motor-start command,
or pump fault-reset source. OPC UA owns supervisory run/stop, reset, mode, setpoint and
chiller intent. Both interfaces still feed the same canonical request and Phase 2 authority.

Logical `30001` means input-register area, first element, **protocol address 0**.
Likewise `40017` is holding-register address **16**, not wire address 40017.
The area comes from the function code, not a prefix transmitted on the wire. Each area
has its own address space. Holding 40001–40006 are deliberately unmapped: input telemetry
offsets cannot accidentally alias a numeric command. Temperature, chiller power and alarm
state are not mapped into this pump device, and no write operation can create them.

| Logical | Zero-based address | Canonical source / meaning | Type / signedness | Scale | Unit | Access | Engineering / raw valid range |
|---|---:|---|---|---:|---|---|---|
| 30001 | 0 | `pump.p101.flow` | uint16 unsigned | 0.01 | kg/s | R | 0–655.35 / 0–65535 |
| 30002 | 1 | `pump.p101.head` | uint16 unsigned | 0.01 | m | R | 0–655.35 / 0–65535 |
| 30003 | 2 | `pump.p101.differential_pressure` | uint16 unsigned | 0.01 | kPa | R | 0–655.35 / 0–65535 |
| 30004 | 3 | `pump.p101.command`, final applied speed | uint16 unsigned | 0.01 | % | R | 0–100 / 0–10000 |
| 30005 | 4 | `pump.p101.state` code | uint16 unsigned enum | 1 | 1 | R | 0–4 |
| 30006 | 5 | `pump.p101.owner` code | uint16 unsigned enum | 1 | 1 | R | 0–3 |
| 10001 | 0 | Pump control state RUNNING | Boolean bit | 1 | 1 | R | false/true |
| 10002 | 1 | Pump control state STARTING | Boolean bit | 1 | 1 | R | false/true |
| 10003 | 2 | Pump control state STOPPING | Boolean bit | 1 | 1 | R | false/true |
| 40017 | 16 | `pump.p101.manual_request`, stored manual speed intent | uint16 unsigned | 0.01 | % | RW | 0–100 / 0–10000 |

State codes: OFF=0, STARTING=1, RUNNING=2, STOPPING=3, FAULTED=4 (P-101 currently has no
modeled fault source). Owner codes: AUTO=0, MANUAL=1, SEQUENCE=2, INTERLOCK=3. A RUNNING
control-state bit is not an assertion of nonzero flow; read the pump flow input register.
Removed addresses: coils 00001/00002 (wire 0/1) formerly aliased plant RUN/reset, and
10004 (wire 3) exposed a chiller permissive rather than pump-local status. The entire
coil area is now unsupported. Do not interpret this as a new device-local start/reset API.
AUTO/MANUAL and chiller requests are available through OPC UA; Modbus stores manual pump
speed without inventing a separate local controller or bypassing current mode.

**Encoding:** unsigned single-register integers only; engineering=raw×scale. Numeric
readback rounds to nearest integer using Python ties-to-even, error at most half a
scale increment; there is no truncation, wrapping or silent saturation. An unavailable
or out-of-representation measurement returns exception 04 for the read. Register bytes
are big-endian (high byte first). Word order is inapplicable because each value occupies
one word. Discrete-input response bits follow Modbus least-significant-bit-first packing.
No coil value encoding is accepted because this device exposes no coil area.

Supported data access: FC2 discrete inputs, FC3 holding registers, FC4 input registers,
FC6/16 single manual-speed writes. FC16 must target the single mapped holding register.
Input registers and discrete inputs have no Modbus write function; holding addresses at
the same offsets are unmapped and cannot change telemetry. Coil reads/writes (FC1/5/15),
mask writes (FC22) and combined read/write (FC23) return illegal function 01 without any
request mutation. Unmapped/cross-boundary supported-area ranges → 02; invalid command raw
values → 03; unavailable/unrepresentable telemetry → 04; unknown device → 0B. The library
performs standard function framing and packet decoding. The map has no floats, multiword
values or signed values. Only holding 40017 / wire 16 is writable.

Example: canonical/OPC UA flow 16.00 kg/s → input 30001 / address 0 raw 1600 (0x0640).
Manual 65.00 % → write raw 6500 to holding 40017 / address 16. In AUTO this changes only
stored intent; in MANUAL it enters Phase 2 selection, sequencing and safety. Requests
cannot directly set head/flow/pressure or force equipment RUNNING.

## Acceptance and deliberate deferrals

`tests/integration/test_protocols.py` uses real localhost clients for hierarchy, stable
NodeIds, scalar types, EUInformation, start/end/source/server times, quality, every
read-only UA tag, invalid type/range/array, request routing, PID response, register
addressing/scaling/status/identity, wire byte order, absent coil/supervisory authority,
invalid addresses/values/functions, concurrent network writes, clean
listener shutdown, identity URIs and real data-change subscriptions. The cross-protocol
safety test uses OPC UA MANUAL/run/100% chiller intent plus Modbus 10% pump speed to
prevent cooling, 80% to establish permissives, and then zero speed to trip in the same
scan. OPC UA STOP/reset/restart and safe retained-pump shutdown still pass Phase 2.
`tests/unit/test_protocol_runtime.py` verifies duplicate rejection, immutable snapshots,
atomic request validation/concurrent replacement, reset consumption, full-speed numerical
preflight and exact equality with existing Phase 2 samples for an identical request schedule.

All Phase 1/2 sources and acceptance tests remain unchanged. There is no new controller,
physics model, alarm workflow, user UI, AI authority, fault injection, persistence or
hardware. Phase 3 owns server presentation; the separate Phase 4 subscribing/polling
client now acquires these interfaces. See [EDGE_GATEWAY.md](EDGE_GATEWAY.md) and ADR-0005
for normalization, source health, reconnects, bounded memory buffering and replay semantics.
Static identity/map definitions live in `identity.py` / `modbus_map.py` and are shared
with acquisition; wire addresses, types, access and command authority are unchanged.
MQTT, databases, durable store-and-forward, historian, twins, AI and hardware remain later.

## Phase 10 local decision boundary

The existing Phase 3 runtime assigns a monotonically increasing revision to every
accepted request batch. The Phase 10 owner uses an expected revision to prevent
overwriting newer operator intent. Phase 10 serves the same OPC UA and Modbus
presentations with remote request writes disabled. Phase 3 demonstrations retain
their existing access defaults. See [Phase 10](CONSTRAINED_AI_OPERATIONS.md).
