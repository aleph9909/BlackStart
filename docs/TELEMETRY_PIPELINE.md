# MQTT and persistence — Phase 5

## Purpose, input and authority

`packages/telemetry` transports and stores the existing Phase 4 `TelemetryRecord`.
The normal service consumes `gateway.records()`; it never acquires industrial values
itself or imports acquisition clients, ProtocolRuntime, controllers or physics. The
Phase 4 output schema, canonical identity, type/unit/classification, quality and clocks
retain their meaning. SQL rows and outbox entries are storage representations, not a
second plant or telemetry authority.

```mermaid
flowchart TD
    Edge["Phase 4 normalized records"] --> Queue["Bounded ingress FIFO"]
    Queue --> Writer["PostgreSQL transaction"]
    Writer --> Events["Typed telemetry history"]
    Writer --> Outbox["Durable MQTT outbox"]
    Outbox --> Publisher["Independent MQTT publisher"]
    Publisher --> Broker["Mosquitto broker"]
    Broker --> Subscriber["External subscribers"]
    Publisher -->|"After PUBACK"| Outbox
```

There are no command topics, MQTT subscriptions, command handlers or plant write APIs.
The publisher's idle connection monitor uses the client message iterator without
subscribing to anything. An unsolicited inbound packet can never become a control action.
Operator/control write interfaces remain Phase 3 concerns; Phase 2 remains the final
command and alarm authority. The demo supplies run intent from a separate driver before
acquisition starts. No production path starts or commands the plant.

## Libraries and infrastructure

| Component | Choice / rationale |
|---|---|
| MQTT client | `aiomqtt>=2.5.1,<2.6`; maintained asyncio client supporting Python 3.12 and MQTT 5, with awaited QoS 1 publication |
| Broker | Eclipse Mosquitto 2, tested with Ubuntu's 2.0.18 package; real external process, not application broker code |
| Database driver | `asyncpg>=0.32,<0.33`; native asynchronous PostgreSQL driver, explicit SQL and transactions, no ORM |
| Type checking | `asyncpg-stubs>=0.32,<0.33` is development-only |
| Database | Ordinary PostgreSQL 16 in acceptance; no extension required |

References: [aiomqtt release](https://pypi.org/project/aiomqtt/2.5.1/),
[client API](https://aiomqtt.bo3hm.com/developer-interface),
[asyncpg](https://magicstack.github.io/asyncpg/current/),
[Mosquitto](https://mosquitto.org/).
TimescaleDB was considered but is not required for Phase 5 scale or acceptance criteria.
Tag/time and source/time indexes provide the required ordinary PostgreSQL queries.

## MQTT transport contract

MQTT **5**, QoS **1**, `retain=false` for every event. Awaited publication completes
after PUBACK; only then does the application mark the outbox row published. MQTT may
deliver at least once: reconnect, process death or database failure after broker
acknowledgement but before the mark can produce another publication. This is not
distributed exactly-once delivery. Subscribers should use the unchanged `event_id`
to handle replay within its documented identity scope.

Topic generation is a pure function:

`blackstart/v1/telemetry/{canonical-name-with-slashes}/{source}`

Canonical segments must match lowercase letters followed by lowercase letters, digits
or underscores; dots delimit nonempty segments. Empty segments, `/`, `+`, `#`, whitespace,
NUL and malformed names are rejected. Source suffixes are `opcua` and `modbus`.

| Canonical identity | Example topic |
|---|---|
| `plant.chws.temperature` | `blackstart/v1/telemetry/plant/chws/temperature/opcua` |
| `pump.p101.flow` | `blackstart/v1/telemetry/pump/p101/flow/opcua` |
| `pump.p101.flow` | `blackstart/v1/telemetry/pump/p101/flow/modbus` |
| `chiller.ch01.actual_cooling` | `blackstart/v1/telemetry/chiller/ch01/actual_cooling/opcua` |
| `control.chws.output` | `blackstart/v1/telemetry/control/chws/output/opcua` |
| `alarm.loss_of_flow` | `blackstart/v1/telemetry/alarm/loss_of_flow/opcua` |

Useful subscriptions: `blackstart/v1/telemetry/#` for everything,
`blackstart/v1/telemetry/pump/p101/#` for P-101, and
`blackstart/v1/telemetry/pump/+/flow/+` for pump-flow observations from either source.
Matching values from OPC UA and Modbus are independent observations. They are never
collapsed or silently overwritten; endpoint and source also remain explicit in payload.
No retained current-status namespace or separate event taxonomy is introduced.

## Payload, types, quality and time

`serialization.serialize(record)` reuses `record.to_dict()` exactly, with schema version
**1**, sorted JSON keys, compact separators, UTF-8 and no NaN/Infinity. This one serializer
is used for durable outbox bytes and network publication. Identity-v2 gateway records add
`identity_version=2` and `source_metadata.source_run_id`; legacy records retain their exact
original shape and hash. It preserves:

| Field group | Fields |
|---|---|
| Identity | `schema_version`, `identity_version` (new records), `event_id`, `sequence`, `canonical_name` |
| Meaning/value | `value`, `data_type`, `engineering_unit`, `classification`, `quality` |
| Provenance | `source_protocol`, `source_endpoint` |
| Time | `source_timestamp`, `observed_timestamp` |
| Metadata | `address`, `generation`, `clock`, `raw_status`, `server_timestamp`, `error`, optional `source_run_id` inside `source_metadata` |

Double values must be finite Python floats; Boolean and String values retain their
native types. There is no bool/number/string coercion. Missing values remain null with
their original quality. All six Phase 4 qualities are persisted: GOOD, UNCERTAIN, BAD,
UNAVAILABLE, COMMUNICATION_ERROR and DEVICE_ERROR. Missing values never become healthy
zero; valid zero and false remain typed observations. Invalid input fails validation
before retry, rather than blocking the writer forever as a supposed network outage.
PostgreSQL-unrepresentable NUL text is rejected explicitly.

UA source timestamps retain the synthetic **2000-01-01 UTC + simulation seconds** clock
and interval-start/end meaning. They are not actual plant UTC. Modbus source timestamps
remain null. Observed UTC and optional protocol server UTC remain separate. PostgreSQL
TIMESTAMPTZ stores instants; the exact serialized envelope also retains the original ISO
offset/spelling for lossless history reconstruction and event identity. `ingested_at`,
outbox creation and publication timestamps are database wall time, never source time.
Acquisition and publication processing order are not physical chronology.

## Database schema and migration

`packages/telemetry/migrations/0001_phase5_telemetry.sql` ships as package data, including
in built wheels. `TelemetryRepository.initialize()` creates the configured schema
(default `blackstart`), serializes migration setup using an advisory transaction lock,
and tracks version/checksum in `schema_migrations`. Repeated initialization is idempotent;
modified migrations or unsupported database versions fail explicitly. No DDL runs per
record and arbitrary existing tables are never silently rewritten.

| `telemetry_events` columns | Representation |
|---|---|
| `id` / `event_id` | Generated BIGINT database key / unique 64-character Phase 4 event identity |
| `schema_version`, `canonical_name`, `data_type` | Payload version and queryable identity/type |
| `value_double`, `value_boolean`, `value_text` | DOUBLE PRECISION, BOOLEAN, TEXT; typed nullable values |
| `engineering_unit`, `classification`, `quality` | Explicit semantic and quality columns |
| `source_protocol`, `source_endpoint` | Distinct transport provenance |
| `source_timestamp`, `observed_timestamp` | Nullable native and required receive TIMESTAMPTZ |
| `source_generation`, `source_address`, `source_clock` | Native acquisition metadata |
| `raw_status` | BIGINT: unsigned 32-bit UA codes can exceed signed INTEGER |
| `server_timestamp`, `source_error`, `edge_sequence` | Optional server time/error and process sequence |
| `ingested_at` | Database wall-clock ingestion timestamp |

CHECK constraints enforce scalar type/column agreement, GOOD/nonmissing values, finite
doubles, quality/protocol/clock enums, nonnegative sequence/generation and raw status range.
Exactly one typed value column is populated for a value; all are null for a missing
non-GOOD observation. Tag/observed-time and source/observed-time indexes support history;
a partial alarm index supports Boolean alarm observations. There is no new alarm engine.

`mqtt_outbox` stores generated ID, event FK, topic, exact JSON UTF-8 BYTEA payload,
QoS/retain policy, creation/publication timestamps, attempt count and last error class.
`UNIQUE(event_id, topic)` prevents duplicate publication intent. A partial pending-ID
index serves `WHERE published_at IS NULL ORDER BY id LIMIT ...`.

`store(record)` inserts telemetry and outbox in **one transaction**. An exact event replay
is a harmless no-op, creating neither a second event nor a second outbox row. First
committed observation wins; a replay with a later receive time does not rewrite history.
Outbox failure rolls back its telemetry insert. Database surrogate IDs are not canonical
telemetry identities. Sequence gaps from rolled-back inserts are normal.

### Acquisition-run identity

Each `EdgeGateway` constructor generates one UUID4 acquisition-run identity; its shared
emit boundary adds it to both protocols' records before deduplication. A run is one gateway
instance's acquisition lifecycle. Reconnects retain this ID and increment the independent
source generation; a new gateway gets a new ID. Thus repeated deterministic simulations
with identical source times, values, endpoints and generation 1 persist independently.

Identity v2 hashes `[2, source_run_id, ...legacy_identity_fields]` using the existing
deterministic JSON list encoding. The remaining fields, timestamp selection and exclusions
are unchanged; see [EDGE_GATEWAY.md](EDGE_GATEWAY.md#acquisition-run-identity-and-compatibility)
for the exact algorithm. Identical same-run source events retain their ID, and exact replay
still inserts neither duplicate telemetry nor duplicate outbox intent. Matching dual-protocol
values remain separate. Serialization, persistence and publication never regenerate run IDs.

Payload schema remains v1 with two additive fields. `deserialize()` accepts legacy payloads
without either field, verifies the original identity-v1 hash, and preserves their bytes when
reserialized. Version 2 requires a canonical UUID run field; unknown/mismatched versions or
hashes fail explicitly. Old committed outbox bytes remain publishable without decoding or
rewriting. Legacy identity collisions are preserved as legacy semantics, not reinterpreted.

Migration `0001` and its checksum are **unchanged**. Existing BYTEA outbox envelopes already
preserve the new fields for history reconstruction; current queries need no new indexed
columns, so no follow-up migration is necessary. The database schema-version constraint
remains 1 and the existing unique event ID still owns durable replay protection. UUID4
uniqueness is probabilistic; no globally distributed exactly-once guarantee is claimed.

## Outbox, health, retries and bounded loss

The writer and publisher run independently. With MQTT unavailable, committed events
continue entering PostgreSQL and outbox intent remains durable. Broker recovery opens a
fresh MQTT session and resumes ascending outbox-ID processing. Neither failure deletes
pending rows. Publication attempts increment before send; failure keeps the row pending
and records the error class; PUBACK precedes the publication timestamp update. A Phase 5
process restart can resume the same committed backlog using `--outbox-only`. The publisher
sends the exact stored bytes, preserving event ID, acquisition-run ID and identity version;
a publisher runtime/client identity never replaces acquisition provenance.

One publisher per database schema is the supported development deployment. Selection
order is stable within that publisher, not a global multi-worker or physical-time order.
Multiple concurrent publishers could duplicate/reorder delivery; no distributed leases,
worker coordination or exactly-once infrastructure are claimed.

PostgreSQL is the durability boundary. While it is unavailable, the writer retains at
most one current unconfirmed record and the ingress FIFO holds **1024** records by
default. FIFO overflow **drops oldest** and increments `ingress_dropped`. The Phase 4
gateway has its own separately bounded FIFO/drop counter. No unbounded downstream list,
disk spool, hidden SQLite store or memory-only MQTT backlog is introduced. Publication
batches are capped at 64 by default (configuration maximum 1024).

Transport retry defaults are deterministic **1, 2, 4, 5, 5… s**, independently configurable
for database and MQTT. Expected connection/timeouts/shutdown errors retry; schema,
authentication, constraint and programming failures surface instead of retrying forever.
Interrupted/error leases are terminated before returning to the pool. The known asyncpg
`cannot switch to state ... another operation ...` failure after server termination is
classified as a lost protocol connection, invalidated and retried; unrelated internal
errors remain fatal ([upstream issue](https://github.com/MagicStack/asyncpg/issues/1069)).
The asyncpg pool replaces failed connections after PostgreSQL returns; committed schema
and data remain on disk. MQTT failure does not stop database ingest; database retry does
not block industrial acquisition and a connected MQTT session can remain open.

`pipeline.health` is an immutable snapshot: database and MQTT state
(DISCONNECTED/CONNECTING/CONNECTED/RECONNECTING), last successful commit/publication,
last error class, cumulative/consecutive failures, successful connectivity transitions,
last-known pending count, ingress drops, stored/duplicate/published counts and shutdown
unconfirmed count. Database backlog count is observed independently of MQTT connectivity.
Pending count is a sampled database observation, not a transactionally synchronized
global metric; it becomes unknown after an observed database read failure. No active
metrics/dashboard service is implemented.

Shutdown stops acquisition/consumption, closes ingress, allows a configurable **5 s**
writer drain, then cancels workers and closes MQTT/pool resources. Database operations
and pool cleanup use bounded timeouts. Already committed outbox remains durable;
unconfirmed current/queued records at the deadline are counted separately. A commit
whose acknowledgement was lost may already exist in the database: `shutdown_unconfirmed`
does not pretend to distinguish that from definite loss. Replaying an uncertain commit
is safe under the same event identity.

Durable MQTT store-and-forward applies **only to events committed to PostgreSQL**.
Arbitrary events produced during a long database outage cannot be guaranteed beyond
finite memory. There is no end-to-end lossless or exactly-once claim.

## Query and audit boundaries

`TelemetryRepository` exposes `initialize()`, `store(record)`, `history(name,start,end)`,
`latest(name)`, `recent_alarms(since)`, `by_source(protocol,start,end)` and `close()`.
History uses **observed time**, aware half-open `[start,end)` intervals and bounded limits;
optional source filters preserve dual acquisition paths. Latest uses observed time then
database ID as tie-breaker. Alarm queries include active and cleared observations.

Results are `HistoricalEvent(database_id, ingested_at, record)`. The record is reconstructed
from the exact durable envelope, preserving original identity/time offsets/types; typed
columns drive indexed filtering. Published outbox rows are retained for that reconstruction
and publication provenance. The integrated deployment offers explicit paired retention
of expired events and their acknowledged envelopes. Pending rows are preserved.
See [deployment maintenance](DEPLOYMENT.md#storage-retention-and-backup).

The repository appends event history and changes only outbox bookkeeping. It records
observations and ingest/publication provenance, **not operator-command audit history**.
No actor, authenticated request, acknowledgement workflow or accepted-action evidence is
invented. Phase 3 requests still lack durable operator audit. Applied command/mode/alarm
observations do not prove who requested an action or that an accepted request completed.
Database administrators can modify data; this is not tamper-evident regulated audit.

## Running locally and configuration

Install Python dependencies and native development infrastructure (Ubuntu example):

```bash
python -m pip install -e '.[dev]'
sudo apt-get install postgresql-16 mosquitto
```

The Ubuntu packages provide local services. Start them if needed with
`sudo systemctl start postgresql mosquitto`. Alternatively, with the packaged broker
stopped, `mosquitto -p 1883` runs a foreground development broker bound locally.
For a new PostgreSQL installation, provision a role/database once:

```bash
sudo -u postgres createuser --pwprompt blackstart
sudo -u postgres createdb --owner=blackstart blackstart
# Supply the chosen password through your environment, not a committed DSN:
read -rs -p 'PostgreSQL password: ' PGPASSWORD
export PGPASSWORD
export BLACKSTART_POSTGRES_DSN='postgresql://blackstart@127.0.0.1/blackstart'
```

Run existing industrial servers, a configured PostgreSQL database/role, and Mosquitto
independently. Use environment configuration for credentials:

```bash
python -m services.industrial_protocols
# In another terminal, with BLACKSTART_POSTGRES_DSN supplied by your environment:
python -m services.telemetry_pipeline --duration-s 30
# Resume only an existing durable backlog:
python -m services.telemetry_pipeline --outbox-only --duration-s 10
```

| Setting | Default / configuration |
|---|---|
| PostgreSQL DSN | `BLACKSTART_POSTGRES_DSN` or `--postgres-dsn`; default `postgresql://127.0.0.1/blackstart` |
| Schema | `BLACKSTART_POSTGRES_SCHEMA` / `--schema`; `blackstart` |
| MQTT host/port | `BLACKSTART_MQTT_HOST`, `BLACKSTART_MQTT_PORT` / CLI; `127.0.0.1:1883` |
| MQTT credentials | `BLACKSTART_MQTT_USERNAME`, `BLACKSTART_MQTT_PASSWORD`; optional, excluded from repr |
| MQTT client ID / QoS | `--mqtt-client-id`, `--mqtt-qos`; `blackstart-telemetry`, 1 (other QoS rejected) |
| Ingress | `--ingress-capacity`; 1024 |
| Outbox | `--outbox-batch-size`, `--publish-interval-s`; 64, 0.2 s between nonfull batches |
| Retry | `--db-retry-initial-s`, `--db-retry-cap-s`, `--mqtt-retry-initial-s`, `--mqtt-retry-cap-s`; 1/5 s |
| Drain | `--drain-timeout-s`; 5 s |
| Industrial endpoints | `--opcua-endpoint`, `--modbus-host`, `--modbus-port`; Phase 3 loopback defaults |

Credentials are not committed. Exception-class health avoids leaking credential-bearing
connection messages. Prefer the DSN environment variable over command-line secrets.
This remains development plaintext networking; production TLS, PKI, credential lifecycle,
authorization and OT deployment controls are outside this phase.

Run the disposable full-stack acceptance as a **non-root user** with PostgreSQL 16 and
Mosquitto binaries installed:

```bash
python -m services.telemetry_pipeline.demo
```

It owns temporary data/config directories and random loopback listeners; existing local
clusters/brokers are never stopped or modified. It starts the controlled plant via a
separate driver, compares both protocol observations, persists/publishes them, interrupts
and restarts each sink while plant/acquisition continue, and queries five-minute history.
`BLACKSTART_POSTGRES_BIN` and `BLACKSTART_MOSQUITTO_BIN` select native binary locations.
Temporary lab data is intentionally removed after acceptance; the normal service uses
your independently managed persistent PostgreSQL database.

## Verification and Phase 6 handoff

Unit tests exercise topics, schema/type/quality/time serialization, configuration and
health. Integration tests use real PostgreSQL and Mosquitto for constraints, migrations,
atomic rollback, idempotency, queries, QoS payloads, sink outages, bounded overflow,
bounded shutdown and an actual publisher-process stop/restart. A full-stack test crosses
real Phase 3 sockets and Phase 4 acquisition; unchanged operator requests and an
architectural import/write check preserve the command boundary.

CI uses Ubuntu 24.04, PostgreSQL **16** and Mosquitto **2.0.18-1build3** native packages.
Isolated owned processes provide health-checked startup and exact stop/restart control
for acceptance, without external hosted infrastructure. `BLACKSTART_REQUIRE_TELEMETRY_TESTS=1`
makes missing services a failure in CI. Developer runs may explicitly skip database
acceptance when binaries or a non-root execution account are unavailable; unit/broker
checks still run. The complete non-skipping suite and all Phase 1–5 demos run in CI. Acceptance records
an initial **424 passed** (357 baseline + 67 Phase 5 cases). The final identity fix adds
22 regression cases for **446 total**: frozen v1 payload/hash compatibility, v2 identity
and validation, fresh run IDs, identical real deterministic acquisitions persisted as two
rows, exact replay and both legacy/new actual publisher-process restart. Existing real
reconnect, cross-protocol and MQTT tests now assert the run/version/payload contracts.
Required-infrastructure CI must pass all 446 with zero skips and all Phase 1–5 demos.
Local managed-workspace validation is **427 passed / 19 explicitly skipped PostgreSQL
cases**, with real Mosquitto exercised locally, Ruff clean and strict mypy clean for 58
source files; this is not a claim of local PostgreSQL execution. The built wheel includes
the exact unchanged migration SQL.

Phase 6 can consume MQTT schema v1 or repository queries and health snapshots. No REST
API, metrics stack, Grafana, HMI, fault laboratory, twin, AI, hardware, command ingestion,
second event bus or database extension is introduced. Known limits include finite memory
before commit, legacy identity scope, at-least-once delivery, no retention
policy, one supported publisher per schema and development security.


## Phase 6 monitoring handoff

`--metrics-port` enables the official Prometheus exporter around this service's existing
gateway/pipeline instances. Neutral timing notifications observe successful transaction
return and awaited PUBACK; failures in those observers are counted and isolated from
the durable path. Outbox selection additionally returns its existing creation timestamp,
and a background count/min query samples only pending rows outside the scrape handler.
No migration, payload/schema, event identity or transactional outbox policy changes.

Grafana queries typed process history through a separate SELECT-only account, while
Prometheus stores service health/counters/latencies. Publish latency starts at outbox
creation, not the edge-observed or synthetic source clock. Native acceptance validates
real datasource queries, least-privilege denials, four service outages and browser
screenshots. See OBSERVABILITY.md and ADR-0007; later fault/twin/AI phases remain deferred.

## Phase 9 investigator read path

A dedicated SELECT-only view exposes typed history, acquisition-run UUID and the retained
publication mark. The role has no raw outbox or writer access. Phase 5 remains the durability
boundary. See [AI_INVESTIGATOR.md](AI_INVESTIGATOR.md).
