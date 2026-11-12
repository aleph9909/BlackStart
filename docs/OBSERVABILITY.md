# Phase 6 — Industrial observability

BlackStart has a real Grafana UI over the existing simulated chilled-water plant.
PostgreSQL remains the source of process history. Prometheus stores service monitoring
measurements. Grafana queries both through provisioned, stable datasource identities.
There is no dashboard command interface or new plant/control/physics behavior.

## Start the complete local environment

From the repository root, with Docker and Docker Compose v2 installed:

```bash
docker compose -f observability/compose.yaml up --build -d
```

Open **http://localhost:3000/**. The home dashboard is Plant Overview. Prometheus is
available at **http://localhost:9090/**. Only these web ports are published, bound to
loopback; the industrial servers, broker, database and metrics endpoint are on the
stack's internal network. Anonymous Grafana access is Viewer only, and provisioned
dashboards/datasources cannot be edited through that view.

The stack starts PostgreSQL, Mosquitto, a migration/reader-role bootstrap, an independent
scripted plant, the existing edge/telemetry service with metrics, Prometheus and Grafana.
The bootstrap must succeed before the telemetry writer or Grafana starts. Versions are
explicit: Grafana OSS 13.3.0, Prometheus LTS 3.13.5, PostgreSQL 16.15 and Mosquitto 2.0.18.
Default local demonstration passwords can be overridden using `BLACKSTART_DB_PASSWORD`
and `BLACKSTART_GRAFANA_DB_PASSWORD`; they are not production credentials.

The independent `services.observability.plant` driver runs the existing Phase 2 acceptance
schedule: startup, load change, legitimate MANUAL loss of circulation, hard trip, reset,
recovery and orderly stop. At simulation 1230 seconds it restarts and remains in AUTO
for continued inspection. Each scan still advances exactly one simulated second; the
default 0.05-second wall pacing accelerates presentation, not physics or controller dt.
The terminal and dashboards clearly identify the simulated plant. No control request
originates from Grafana, Prometheus, metrics, edge acquisition or history queries.

```bash
docker compose -f observability/compose.yaml logs -f telemetry
docker compose -f observability/compose.yaml stop
docker compose -f observability/compose.yaml start
```

Named volumes preserve PostgreSQL telemetry/outbox, Prometheus monitoring history and
Grafana configuration across container restarts. `docker compose ... down` removes
containers and the network while keeping those volumes. Data removal requires the
operator's explicit `down -v`; no application retention or cleanup policy is introduced.

## Provisioned dashboards

| Dashboard | Stable UID | Main engineering questions |
|---|---|---|
| BlackStart / Plant Overview | `blackstart-plant` | CHWS/CHWR, applied setpoint, circulation, cooling/load, equipment/mode, safety, source health and signal age |
| BlackStart / Controls & Safety | `blackstart-controls` | PV versus applied SP, PID versus final command, P/I/D/error, ownership/sequencing, permissives/interlocks and alarm history |
| BlackStart / Equipment & Process History | `blackstart-history` | Thermal/load response, pump flow/head/DP/command, requested versus actual cooling, equipment states and independent UA/Modbus observations |
| BlackStart / Edge & Pipeline Health | `blackstart-health` | Acquisition connections/reconnects, buffering/loss, persistence, broker availability, backlog/age, latency and monitoring health |

Only standard Grafana text, stat, time-series, state-timeline and table panels are used.
Large process values lead the overview; state colors encode meaning rather than decoration.
A static text process diagram follows the existing topology: building/heat load → CHWR
return inventory → P-101 circulation → CH-01 evaporator → CHWS supply inventory → building.
This does not add a pipe network, a sensor, another pump or any new physical component.

Files live in `observability/grafana/dashboards/` and are generated deterministically by
`services.observability.dashboards`. After editing the builder:

```bash
python -m services.observability.dashboards
```

File provisioning in `observability/grafana/provisioning/` loads every dashboard and both
datasources automatically. Their UIDs are `blackstart-postgres` and `blackstart-prometheus`.
The SQL schema is explicitly `blackstart`; this supplied deployment does not silently
follow an arbitrary service `--schema` setting. Adapting it requires updating the builder
and reader grants together. Legacy and identity-v2 events share the same typed history
and are both queryable. No acquisition-run selector or new database migration is added.

## Quality, time and presentation

The time picker uses **edge-observed UTC**, `telemetry_events.observed_timestamp`.
OPC UA's source clock is the synthetic year-2000 epoch plus simulation seconds and is
never used as actual calendar time or a communication-latency origin. Modbus source time
remains null. `system.simulation_time` is explicitly labeled simulation seconds.

Numeric histories use typed Double columns and GOOD observations. Failed/unavailable
observations participate in the query and become nulls; they are not filtered away to
connect two good readings across an acquisition failure. Downsampled display buckets
containing a failed observation become gaps. Charts do not span nulls. Raw measurements
are not fabricated or interpolated into new history rows.

Latest-value panels select the newest observation, including its quality, at the selected
range end. A newest bad record yields UNAVAILABLE or UNKNOWN instead of an older healthy
number. They may look before the range start, because a stable UA value may not have
issued another notification. Categorical timelines can seed the state as of the range
start. Setting-derived numeric displays explicitly label step-held presentation; endpoint
seeds/caps are query-time presentation, never new persisted observations. Invalid quality
breaks that held state. Temperatures remain observations rather than held measurements.

Permissive `true` is SATISFIED and `false` is NOT SATISFIED. Interlock/alarm `true` is
ACTIVE/TRIPPED and `false` is INACTIVE/CLEAR. Bad or missing safety data is UNKNOWN, never
healthy. PID output remains distinct from the final gated chiller command, and signed
P/I/D contributions are not clamped to the 0–100% physical-command range.

| Concept | Meaning | Evidence shown |
|---|---|---|
| Signal age | Current wall UTC minus the latest stored observation of a particular signal | PostgreSQL latest observation and quality |
| Source health | Connected and without a current acquisition error | Existing UA/Modbus health snapshots scraped by Prometheus |
| Pipeline health | Current database and broker connection/progress state | Independent Phase 5 sink health snapshots |
| Processing latency | Delay at a real commit or acknowledgement boundary | Defined histograms below |

A constant UA flow/state/setpoint can age while the subscription session remains healthy.
No arbitrary signal-age threshold is used to declare the source disconnected. Matching
UA and Modbus values remain separate observations; their acquisition times are not assumed
synchronized. MQTT service health and database availability are separate failure conditions.

SQL queries target canonical names, protocol and observed-time intervals using existing
indexes. Latest/safety tables use targeted lateral lookups rather than scanning all history
to decode envelopes. Longer trend ranges use Grafana time grouping. No panel decodes the
outbox BYTEA payload, and Grafana receives no access to that table.

## Service metrics

The existing `services.telemetry_pipeline` composition owns a single exporter for its
existing gateway and pipeline instances. Metrics do not create another protocol client.
The original service remains usable with metrics disabled:

```bash
python -m services.telemetry_pipeline --metrics-port 9108
# /metrics is then available on http://127.0.0.1:9108/metrics
```

`--metrics-host` defaults to loopback. `--metrics-sample-interval-s` defaults to 1 second
and must be at least 1 second. The Compose-only bind to `0.0.0.0` makes it reachable by
the internal Prometheus container, without publishing the metrics port to the host.
`--outbox-only` may also expose pipeline metrics; no edge/source series are fabricated
when there is no gateway. The separate Phase 3 process is not instrumented in this phase.

The official `prometheus_client` library provides HTTP exposition, isolated registries,
histograms and process metrics. Scrapes read existing snapshots and cached backlog state,
plus the standard local process collector. They perform no SQL or industrial network I/O.
An independent bounded-time asynchronous query samples only pending outbox count and
minimum creation time; its work scales with pending backlog, not all retained process
history or scrape frequency. Collection failure exposes NaN for unknown count/age, not
zero. Zero count and zero oldest age mean a successfully sampled empty backlog. A
future creation timestamp under database/application clock skew makes age NaN while
preserving the actual pending count; it is not counted as a query failure.

| Metric family | Semantics |
|---|---|
| `blackstart_edge_source_up{protocol}` | Existing healthy source state; protocols are only `opcua` and `modbus` |
| `blackstart_edge_source_reconnects_total{protocol}` | Successful reconnections after the first connection |
| `blackstart_edge_source_failures_total{protocol}` | Cumulative acquisition failures, including device/validation errors |
| `blackstart_edge_source_last_receive_timestamp_seconds{protocol}` | Last receive wall UTC; NaN before any receive |
| `blackstart_edge_buffer_records`, `blackstart_edge_buffer_dropped_total` | Bounded output occupancy and overflow loss |
| `blackstart_edge_duplicate_records_total`, `blackstart_edge_dedupe_evictions_total` | Replay suppression and bounded-key eviction |
| `blackstart_postgres_up`, `blackstart_mqtt_up` | Independent existing sink connection states |
| `blackstart_telemetry_ingested_total`, `blackstart_telemetry_duplicates_total` | Newly committed events and replay no-ops in this process |
| `blackstart_telemetry_published_total` | Acknowledged publications subsequently marked in PostgreSQL |
| `blackstart_telemetry_ingress_records`, `blackstart_telemetry_ingress_dropped_total` | Bounded ingress occupancy and overflow loss |
| `blackstart_telemetry_shutdown_unconfirmed_total` | Unconfirmed records counted at shutdown |
| `blackstart_mqtt_outbox_pending` | Cached pending count, NaN while unavailable |
| `blackstart_telemetry_outbox_oldest_age_seconds` | Current wall UTC minus oldest pending creation UTC |
| `blackstart_mqtt_publish_failures_total`, `blackstart_postgres_failures_total` | Existing sink connection/session/operation failure counters |
| `blackstart_postgres_last_success_timestamp_seconds`, `blackstart_mqtt_last_success_timestamp_seconds` | Existing progress timestamps; connectivity alone does not imply a commit/publication |
| `blackstart_metrics_collection_up`, `blackstart_metrics_collection_errors_total` | Backlog sampling/instrumentation health and cumulative sample failures |
| `blackstart_metrics_last_collection_timestamp_seconds` | UTC of last successful backlog sample |
| `blackstart_metrics_observer_errors_total{stage}` | Visible isolated timing-observer errors; stage is only ingest or publish |
| `process_start_time_seconds`, `process_*` | Standard actual process lifetime/resources; Prometheus `up` shows scrape availability |
| `blackstart_service_start_timestamp_seconds`, `blackstart_service_uptime_seconds` | Exporter/service-composition lifecycle, distinct from operating-system process age |

All counters are monotonic within their owning process and repeated scrapes do not
increment progress. Process restart is visible through `process_start_time_seconds` and
counter resets; no process-local counter pretends to count its own past restarts. Labels
contain no endpoint URLs, run UUIDs, event IDs, timestamps or exception messages.

Latency histograms use bounded buckets from 1 ms through 300 seconds plus +Inf:

* Ingest: application UTC immediately after successful PostgreSQL commit acknowledgement
  minus the record's edge-observed UTC, newly inserted events only.
* Publish: application UTC immediately after awaited QoS 1 PUBACK minus the durable outbox
  creation UTC. This includes backlog waiting and every acknowledged send, including a
  possible replay before the publication mark. It is not edge-to-subscriber latency.

Negative/nonfinite wall-clock deltas are excluded and increment
`blackstart_telemetry_latency_invalid_total{stage}`; clock adjustment is not hidden as zero.
Timing hooks are protocol-neutral and isolated: an observer error is counted rather than
changing telemetry commit, PUBACK, mark ordering or normal pipeline progress. Histogram
instrumentation adds no process values to Prometheus. Scrape intervals are 2 seconds in
Compose and 1 second in the disposable acceptance lab. Dashboards refresh every 5 seconds.

## Read-only PostgreSQL credentials

Grafana uses the dedicated `blackstart_grafana` login with schema USAGE and SELECT on
`blackstart.telemetry_events` only. It receives neither the writer/admin password nor
outbox or migration-table access. It has no superuser, create-role/database, replication,
bypass-RLS or role-inheritance privileges. The provisioning tool refuses an existing
role with memberships or owned objects rather than reusing an unrelated privileged role.
Read-only transactions are an extra default; tests turn that default off and still prove
ACL denial of telemetry writes, schema creation, outbox reads and administrative actions.

`--provision --isolated-database` additionally tightens PUBLIC CREATE/TEMP permissions
only for the stack's dedicated database. Provisioning a separately managed database
without that flag does not rewrite its unrelated PUBLIC policy; its administrator must
review inherited PUBLIC rights. Datasources use server-side access, supplied by supported
environment-variable provisioning. Local plaintext/anonymous development deployment is
not a production OT authentication, certificate or network-security design.

## Native acceptance and screenshots

For a non-root Linux amd64 user with PostgreSQL 16 and Mosquitto installed:

```bash
python -m pip install -e '.[dev]'
bash observability/install-native.sh /tmp/blackstart-observability
export BLACKSTART_GRAFANA_BIN=/tmp/blackstart-observability/grafana/bin/grafana
export BLACKSTART_GRAFANA_HOME=/tmp/blackstart-observability/grafana
export BLACKSTART_PROMETHEUS_BIN=/tmp/blackstart-observability/prometheus/prometheus
python -m playwright install --with-deps chromium
python -m services.observability --screenshots artifacts/observability
# Keep the isolated environment running after acceptance instead:
python -m services.observability --serve
```

The installer checks pinned SHA-256 hashes from the official Grafana and Prometheus
download pages. It installs no software implicitly during tests. The native demo owns
temporary clusters/configs and random loopback ports; it does not touch existing services.
It provisions all four dashboards, executes every SQL/PromQL target through the real
Grafana datasource API, checks real typed values/units and reader permission denials,
and interrupts/restarts PostgreSQL, MQTT, UA and Modbus independently. It verifies that
unknown backlog is not zero, stable UA observation age can coexist with healthy source
state, latest bad numeric/safety values remain unavailable, and operator intent is unchanged.
Browser capture renders actual Grafana pages, not hand-drawn previews.

CI requires `BLACKSTART_REQUIRE_TELEMETRY_TESTS=1` and
`BLACKSTART_REQUIRE_OBSERVABILITY_TESTS=1`, so missing native infrastructure cannot
silently skip acceptance. It runs Ruff, strict mypy, the complete original/new suite,
all Phase 1–5 demonstrations, and Phase 6 browser acceptance. Four real dashboard PNGs
and machine-readable acceptance results are uploaded as the `grafana-observability`
workflow artifact. Local development may explicitly skip missing-service cases; a
root-only workspace cannot run PostgreSQL's non-root cluster, and environments denying
Unix sockets cannot start Grafana's backend datasource plugins. CI is the complete
required-infrastructure proof in those environments.

## Limits and next phase

There is no new alarm engine, acknowledgment workflow, authenticated command audit,
dashboard control, custom React HMI, unsigned visualization plugin, sensor, physical
model, retention policy, fault-injection framework, twin or AI. Histories retain Phase 5
identity and at-least-once MQTT semantics. Finite precommit buffers and upstream acquisition
gaps remain explicit. Monitoring failures can make health unknown; observations do not
grant command authority. Phase 7 fault laboratory and all later roadmap phases remain
unimplemented.

Official references: [Grafana provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/),
[PostgreSQL datasource and read-only role](https://grafana.com/docs/grafana/latest/datasources/postgres/configure/),
[Grafana OSS 13.3.0](https://grafana.com/grafana/download/13.3.0?edition=oss),
[Prometheus releases](https://prometheus.io/download/),
[official Python client](https://prometheus.github.io/client_python/).

### Pinned plugin verification

Native and Compose Grafana use the release-embedded signing key to verify bundled
plugins (`public_key_retrieval_disabled=true`) and disable automatic preinstallation.
This avoids external key retrieval during startup; it does not allow unsigned or
modified plugins. Upgrading Grafana updates the embedded key and bundled plugins
together. Uptime and restart panels explicitly select the telemetry scrape job,
separately from Prometheus self-monitoring.

Browser acceptance fixes one absolute observed-UTC window for the rendered dashboards
and their reference queries. Live source transitions can continue during capture.
