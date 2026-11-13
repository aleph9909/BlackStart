# Edge gateway — Phase 4

## Purpose and authority

`packages/edge` acquires industrial telemetry across real network interfaces and emits
immutable, protocol-neutral `TelemetryRecord` observations. Phase 3 owns the servers,
canonical tags and request bridge; Phase 4 owns clients, normalization and acquisition
lifecycle. The gateway never receives a `ProtocolRuntime`, controller or physical state.
It cannot submit operator requests. Existing Phase 3 operator write interfaces and
Phase 2 command authority remain unchanged.

```mermaid
flowchart TD
    Plant["Physics and Phase 2 controls"] --> Servers["Phase 3 canonical tags and servers"]
    Servers --> UA["OPC UA subscriptions"]
    Servers --> MB["P-101 Modbus polling"]
    UA --> Records["Normalize quality, time and identity"]
    MB --> Records
    Records --> Dedupe["Bounded duplicate window"]
    Dedupe --> Buffer["Bounded FIFO"]
    Buffer --> Consumer["Async consumer interface"]
```

`identity.py` and `modbus_map.py` contain shared static protocol contracts, extracted
without changing the server wire contract. A percentage projection correction uses
floating-point scale factors so valid integer-zero STOP commands retain the declared
Double type; stopped P-101 acquisition no longer fails the encoder. No control/physics
behavior changes. Acquisition imports these and the data-only tag
registry, never the server adapters, runtime, controls, physics or services. Only the
full-stack demo/test orchestrator imports server/runtime objects to start the plant.

## Source configuration

No dependencies are added: the existing asyncua `>=2.0.1,<2.1` and pymodbus
`>=3.13.1,<3.14` implementations provide real clients as well as Phase 3 servers.

| OPC UA setting | Default and behavior |
|---|---|
| Endpoint | `opc.tcp://127.0.0.1:4840/blackstart/` |
| Information-model namespace | `urn:blackstart:industrial`, discovered each session |
| Client ApplicationUri | `urn:blackstart:edge` |
| Monitored items | All **35 read-only** Phase 3 tags; six writable intent tags excluded |
| Publishing interval | 250 ms requested |
| Sampling interval | 250 ms requested per monitored item |
| Queue | 16 values per item, `DiscardOldest=True` |
| Monitoring/filter | Reporting, standard StatusValue data-change behavior |
| Timestamps | Both native source and server timestamps requested |
| Request timeout / watchdog | 2 s / 1 s |

These are requested subscription parameters; a server may revise them. Standard
subscriptions do not guarantee delivery of every simulation scan. A constant value
does not produce a new StatusValue notification merely because source time advances.
The gateway uses subscriptions, without an application process-value polling loop.
The library watchdog monitors transport/server health, not plant process variables.
The complete monitored tag meanings, units and simulation timing bases are in
[PROTOCOLS.md](PROTOCOLS.md). Names/types/units come from the canonical tag definitions.

| Modbus setting | Default and behavior |
|---|---|
| Endpoint / device | `127.0.0.1:1502`, device ID 1, P-101 VFD |
| Poll plan | FC4 address 0 count 6, then FC2 address 0 count 3 |
| Logical notation | 30001–30006 and 10001–10003 respectively |
| Interval | 1 s delay after each completed two-batch cycle; configurable |
| Request timeout | 2 s; library transaction retries and automatic reconnect disabled |
| Writes/holding reads | None; no coil, register write or manual intent acquisition |

Logical register notation is not the wire address: 30001 is input-register address 0.
The shared map decodes six unsigned single-register values:

| Logical | Canonical identity | Decode / unit |
|---|---|---|
| 30001 | `pump.p101.flow` | raw × 0.01 kg/s |
| 30002 | `pump.p101.head` | raw × 0.01 m |
| 30003 | `pump.p101.differential_pressure` | raw × 0.01 kPa |
| 30004 | `pump.p101.command` | raw × 0.01 %, valid raw 0–10000 |
| 30005 | `pump.p101.state` | 0 OFF, 1 STARTING, 2 RUNNING, 3 STOPPING, 4 FAULTED |
| 30006 | `pump.p101.owner` | 0 AUTO, 1 MANUAL, 2 SEQUENCE, 3 INTERLOCK |
| 10001 | `pump.p101.running` | Boolean control-state RUNNING alias |
| 10002 | `pump.p101.starting` | Boolean control-state STARTING alias |
| 10003 | `pump.p101.stopping` | Boolean control-state STOPPING alias |

The three discrete canonical identities name existing device-status bits, classified
as **derived pump control-state status**. They are not extra Phase 3 tags, new sensors,
independent motor feedback or physical state. State/owner decode to the same strings
as OPC UA. Registers retain big-endian bytes, unsigned 16-bit single words (no word
ordering issue). Unknown codes, malformed values and out-of-range speed are BAD with
no value; they never wrap or silently truncate. A short response is a communication
failure. The complete server register/access contract remains in PROTOCOLS.md.

## Output schema, version 1

`TelemetryRecord` is frozen. `to_dict()` returns JSON-ready primitives, ISO 8601 aware
timestamps and `schema_version=1`; it exposes no UA Node or Modbus response objects.

| Field | Type and meaning |
|---|---|
| `canonical_name` | String identity shared with Phase 3 where available |
| `value` | Finite float, Boolean, string or null; never a fabricated healthy zero |
| `data_type` | `Double`, `Boolean` or `String`, from the canonical definition |
| `engineering_unit` | Explicit presentation unit (°C, kg/s, m, kPa, kW, %, s, or dimensionless) |
| `classification` | Retains observation, final command, PID, safety or state meaning |
| `source_protocol` | OPC_UA or MODBUS_TCP; matching names remain distinct sources |
| `source_endpoint` | Configured UA URL or `tcp://host:port/device/id` |
| `source_timestamp` | Native UA source datetime, or null when not provided |
| `observed_timestamp` | Edge receive/processing UTC datetime |
| `quality` | Enum described below |
| `sequence` | Increasing accepted-record counter within this gateway process |
| `event_id` | SHA-256 of the documented event identity |
| `identity_version` | 2 for run-scoped records; absent on legacy v1 records |
| `source_metadata.source_run_id` | Canonical UUID4 shared by both protocols for one acquisition run; absent on legacy records |
| `source_metadata.address` | Canonical UA string NodeId identifier or `FC4:0` / `FC2:0` wire location |
| `source_metadata.generation` | Successful source session generation (first connection 1) |
| `source_metadata.clock` | `simulation_epoch_2000_utc` or `not_provided` |
| `source_metadata.raw_status` | UA integer StatusCode / Modbus exception code, else null |
| `source_metadata.server_timestamp` | UA server UTC time when present, else null |
| `source_metadata.error` | Acquisition/validation diagnostic or null |

The edge performs no second unit conversion on UA values. Modbus explicitly decodes
the server scales above. All underlying physics remains SI and unchanged. Float
comparisons across sources permit ±0.005 engineering units for 0.01-scaled registers,
with ordinary floating-point tolerance. They do not require equal acquisition times.

### Time semantics

Phase 3 UA source timestamps are **2000-01-01 UTC + simulation seconds**, not actual
plant UTC. The gateway retains them exactly, including control interval-start versus
physical interval-end meaning. It retains native server wall UTC separately. Observed
time is actual edge wall UTC (injectable in unit tests), captured when each callback
or Modbus response is processed. A Modbus batch shares one receive timestamp.

Modbus has no native source clock: `source_timestamp=None`, `clock=not_provided`,
`server_timestamp=None`. The gateway never obtains a hidden simulation timestamp from
the runtime or a separate UA value. Transport failure records likewise have no invented
source time. Missing UA timestamps remain missing. There is no stale-time inference,
clock reconciliation or cross-protocol timestamp normalization in this phase.

Physics, FixedStepClock, PID sample time and sequencing stay deterministic. Network
arrival order and wall-clock acquisition are asynchronous; sequence records that
observed order and is not a deterministic simulation scan number.

### Quality

| Condition | Edge quality / value |
|---|---|
| UA Good severity | GOOD / validated typed value |
| UA Uncertain severity | UNCERTAIN / validated typed value |
| UA BadNoData (including info bits), or absent status | UNAVAILABLE / null |
| Other UA bad severity | BAD / null |
| Invalid native Variant type, nonfinite or malformed scalar | BAD / null, validation error |
| Successful Modbus response and valid decode | GOOD / decoded value |
| Modbus exception 04 | UNAVAILABLE / null (Phase 3 unavailable/unrepresentable contract) |
| Other Modbus exceptions | DEVICE_ERROR / null, raw exception retained |
| Transport timeout/disconnect/connect failure | COMMUNICATION_ERROR / null, error retained |

UA raw status is retained even when validation changes normalized quality. These
records describe observations/failures, not a synthetic fresh sample held from the
last good value. A failure emits one affected-point set per failed acquisition attempt;
it does not emit healthy zeros or repeat cached process values as current truth.

## Health and recovery

An asyncua request that wraps an OS-level failure while its socket still appears open
is treated as a communication failure. The source emits failure records and restores
acquisition through the existing fresh-session retry path.

Each source has an independent immutable `SourceHealth` snapshot: protocol, endpoint,
CONNECTED/DISCONNECTED/RECONNECTING, last successful receive, last error, consecutive
failures, successful reconnect count and session generation. `gateway.health` returns
a read-only mapping. Healthy means connected without a current acquisition error;
it is separate from point quality. UA BadNoData callbacks can arrive on a healthy
connection. A Modbus device exception leaves the socket connected but health unhealthy.
Last receive resets transport/acquisition error after a successful callback/poll cycle;
it does not certify every plant signal GOOD.

Sources start DISCONNECTED, attempt in RECONNECTING, become CONNECTED after session/
monitored-item setup or socket connection, and become DISCONNECTED on transport loss.
Expected network/device errors remain local to their source. Retry sleeps are bounded,
deterministic exponential delays **1, 2, 4, 5, 5… s**, configurable initial/cap; no
jitter or busy loop. Success resets the transport retry schedule. Device exceptions
continue at the configured poll interval rather than endlessly replacing a live socket.

Every UA recovery creates a fresh client/session, rediscovers the namespace and rebuilds
all monitored items; no subscription IDs are reused. Modbus recovery creates a fresh
client and resumes both batches. Generations increase on successful connection; first
connection is not counted as a reconnect. Initial failures retain generation zero.
Unavailable namespace/monitored-item setup is a recoverable UA acquisition error.
Missing disconnected-period data is never recovered or interpolated.

Gateway stop cancels both tasks, deletes/closes UA session resources with bounded cleanup,
closes Modbus and wakes consumers. Explicit cancellation checks surround Modbus reads:
the pinned library can consume cancellation inside an outstanding transaction, so a
pending task cancellation is reasserted before another read/retry. A real delayed-response
regression test proves shutdown. Unexpected programming failures fail the task group and
surface through the consumer after queued records drain; they are not silently retried.

## Duplicate identity and bounded output

An identity-v1 event key is SHA-256 of JSON containing, in order: canonical name, source
protocol, endpoint, session generation, native source timestamp **or exact observed
timestamp when no source timestamp exists**, data type, value, quality and raw status.
Sequence and UA arrival/server times are excluded. Thus an exact UA replay in the same
session is suppressed; a later source-time observation with the same value is retained.
Independent Modbus polls use exact receive time, not rounded buckets or value-only
deduplication. Changed quality/raw status and a new session generation remain distinct.
Generation retains initial snapshots after a reconnect, including when source simulation
time restarts with the connection.
Matching UA/Modbus names and values are always separate transport events.

### Acquisition-run identity and compatibility

An acquisition run is the single lifecycle of one `EdgeGateway` instance. Its constructor
creates `source_run_id = str(uuid4())` once; `start()` cannot reuse a started instance.
The gateway's shared `_emit()` attaches this ID to frozen source metadata **before**
deduplication and sequence assignment. Both OPC UA and Modbus normalized observations,
including validation/device/communication failures, therefore carry the same run ID.
Standalone normalization without a gateway can still represent legacy records.

Source generations remain per-protocol successful-connection counters. Reconnecting either
source increments its own generation and preserves the acquisition-run UUID. A new gateway
instance gets a fresh UUID even if source endpoints, generation, deterministic simulation
values, synthetic source time and observed time all repeat. Physics and controls do not
create or consume this identity. UUID uniqueness is probabilistic, not a distributed service.

Run-scoped records use **identity version 2**: prepend `[2, source_run_id]` to the v1
identity list above, then hash using the existing Python `json.dumps(..., allow_nan=False)`
UTF-8 encoding (default separators and escaping). Arrival sequence, server time and observed
time when native source time exists remain excluded. Exact same-run source replay keeps the
same ID; another generation or protocol remains distinct. A replay of an already emitted
record preserves its run ID; reacquiring it through a new gateway is a new observation.

The payload stays **schema version 1**, with additive `identity_version=2` and
`source_metadata.source_run_id` fields on new records. The record's `identity_version`
property is derived from run-ID presence, so no inconsistent internal version is stored.
Records without a run ID retain the exact original v1 hash and serialized shape; their
missing identity version means 1. Decoding validates supported versions, canonical UUIDs,
version/run-field consistency and the event hash, without silently upgrading old records.
Legacy repeated-run collisions remain possible for legacy data only.

Serialization, PostgreSQL history and MQTT retries carry the original record/run identity;
they never allocate one. A publisher restart resumes exact committed outbox bytes even if
new acquisition in that process has a different run UUID. No new database column or migration
is needed: existing outbox payload bytes preserve both additive fields for reconstruction.
Replay idempotency begins at the source record and durable protection begins at commit;
bounded precommit memory, upstream gaps and at-least-once MQTT delivery remain limitations.

`EventDeduplicator` holds at most **4096** keys by default, FIFO eviction; duplicate
hits do not refresh insertion order. `duplicate_records` and `evicted_keys` are visible
counters. Replays beyond eviction may pass. This is bounded process-local replay
suppression, not a persistent exactly-once guarantee or
cross-protocol reconciliation. Source sequence gaps/scan loss cannot be reconstructed.

`EdgeBuffer` defaults to **1024** records, FIFO with **drop oldest** on overflow and
an explicit `dropped_records` counter. Producers never wait on slow consumers. All
sources, normalization, dedupe and queue mutation run on one asyncio event loop; the
short synchronous emit operation has no await, so insertion/sequence assignment is
atomic relative to source callbacks. No locks, threads or extra unbounded staging
queues are introduced by the gateway. UA monitored-item queues are bounded separately.

Close rejects new inserts, wakes waiting consumers and permits queued records to drain
before `BufferClosed`. The FIFO, dedupe and counters are memory-only and disappear on
process exit. Buffer overflow is an explicit loss; dedupe does not replay dropped
records to reconstruct history. Durable store-and-forward is deferred to Phase 5 or
later edge hardening.

## Running and Phase 5 handoff

Start the Phase 3 service in one terminal, then acquisition in another:

```bash
python -m services.industrial_protocols
python -m services.edge_gateway --duration-s 10 --print-every 20
```

The default plant requests STOP; use an independent legitimate Phase 3 operator client
to run it. The gateway itself never starts the plant. Run the self-contained acceptance
demo with the other service stopped:

```bash
python -m services.edge_gateway.demo
```

The demo driver starts the controlled plant before acquisition, checks both flow
observations/time domains, stops/restarts UA while Modbus continues, then stops/restarts
Modbus while changing UA telemetry continues. The gateway survives without restart.
Short test/demo intervals are explicit; the intentionally small demo FIFO can overflow
while the consumer waits for restarts, and prints the drop count. This is measured loss,
not durable recovery. `--opcua-port` and `--modbus-port` select alternate demo listeners.

The acquisition CLI offers endpoints, polling/publishing/sampling intervals, UA queue
size, output capacity, backoff, bounded duration and quiet/print frequency (`--help`).
Ctrl-C shuts down both sources. API consumers need no transport implementation imports:

```python
from packages.edge.gateway import EdgeGateway

async with EdgeGateway() as gateway:
    async for record in gateway.records():
        payload = record.to_dict()  # Phase 5 can consume this schema later.
```

`await gateway.next_record()` is also supported. Consumers compete for one FIFO;
this is not a broadcast bus. The separate [Phase 5 pipeline](TELEMETRY_PIPELINE.md)
consumes this exact interface for transactional PostgreSQL ingest and MQTT publication.

## Verification and limits

`tests/unit/test_edge.py` checks native quality/type/time normalization, map decoding,
invalid payloads, identities, bounded dedupe/buffering, cancellation and backoff.
`tests/integration/test_edge_gateway.py` crosses real localhost servers for all 35 UA
tags and nine Modbus values, cross-protocol scaling, status/errors, independent server
restarts/resubscription, slow consumers and pending-transaction shutdown. Read-only
acceptance records actual Modbus function codes (only FC2/FC4) and proves all six
Phase 3 request fields unchanged. An import/write-call architectural check supplements
those behavioral checks. Existing Phase 0–3 tests remain unchanged.

This is a local development client using the Phase 3 anonymous/plaintext endpoints;
production authentication, certificate/trust lifecycle, OT network deployment and
external server interoperability are not claimed. Subscription scan loss, wall-clock
ordering and Modbus source-time limitations remain explicit. No MQTT, database, disk
spool, historian, metrics dashboard, fault framework, twin, AI, UI or hardware is added
inside this acquisition layer. Phase 5 downstream transport/storage remains separate;
it preserves the Phase 4 clock, quality and memory contracts and the versioned identity
described above.


## Phase 6 monitoring handoff

The existing source health now also retains a cumulative acquisition-failure count.
Modbus reports failed health before emitting an error observation, rather than waiting
for the second batch to finish; one failed polling cycle increments the count once.
Reconnect/session behavior and normalized-record identity are unchanged. The optional
service metrics exporter observes the existing gateway instance, bounded buffer/dedupe
counters and source snapshots without another protocol client. A connected stable UA
signal may have an old observation time; Grafana shows that signal age separately from
session health. Metrics never grant acquisition a control interface. See OBSERVABILITY.md.
