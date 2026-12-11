# BlackStart

BlackStart is a simulated industrial cooling plant and physical-AI
laboratory combining process simulation, controls, industrial protocols, edge telemetry,
fault injection, digital twins, and constrained AI operations.

**Phases 0–10 are merged. Phase 11 adds the operator workstation and deployment profile and is in review.**

Today it runs a deterministic simplified chilled-water plant with:

- independent typed pump speed and chiller capacity commands;
- a centrifugal pump operating point from separately configured pump and hydraulic-loop curves;
- a flow- and temperature-limited ideal chiller evaporator;
- temperature-only dynamic state for two well-mixed water inventories with thermal inertia;
- separate interval equipment observations and explicit before/after transitions;
- a fixed-step simulation clock, CLI experiments, and an acceptance scenario;
- deterministic CHWS PID, equipment sequencing, AUTO/MANUAL ownership, hard interlocks and alarms;
- the retained Phase 0 proportional controller as an optional chiller-only demo;
- conservation, directionality, determinism, equipment, numerical-boundary, and CLI tests;
- one protocol-neutral tag snapshot, a real browsable OPC UA server and a P-101 Modbus TCP device;
- validated protocol requests through Phase 2 authority, read-only telemetry and real network tests;
- a read-only edge gateway with real subscriptions/polling, normalized records, independent reconnects, bounded buffering and replay suppression;
- typed PostgreSQL telemetry history and a durable MQTT 5/QoS 1 outbox, without plant command authority;
- four automatically provisioned read-only Grafana dashboards over PostgreSQL process history;
- Prometheus service metrics for acquisition/pipeline health, data loss, backlog and latency;
- `ruff`, `mypy`, `pytest`, and real-service/browser GitHub Actions acceptance.

This is an understandable engineering learning model, not a design-grade simulator.
Later functionality remains in [ROADMAP.md](ROADMAP.md).

## Run the operator workstation

From the repository root with Docker and Compose v2:

```bash
docker compose up --build -d
```

Open [BlackStart](http://127.0.0.1:8080) when the owner is healthy. The
[operator guide](docs/OPERATOR_INTERFACE.md) has browser screenshots and the
[deployment runbook](docs/DEPLOYMENT.md) covers configuration, private access,
backups and the EC2 handoff. Grafana remains available at
[localhost:3000](http://127.0.0.1:3000). The AI Investigator uses an optional
server-side credential. The workstation's Operations section reads snapshots
from the separately authenticated Phase 10 owner.

## Run the simulator CLI

Requires Python 3.12+:

```bash
python -m pip install -e ".[dev]"
python -m services.simulator
```

The default run lasts 240 steps at 1 s with a 300 kW load, pump speed 0.8, and chiller
capacity request 0.6. These are independently fixed inputs, not autonomous controls.

A customized experiment:

```bash
python -m services.simulator --duration-s 300 --dt-s 0.5 --heat-load-kw 350 --pump-command 0.7 --chiller-command 0.8 --print-every 60
```

Use `--steps` or `--duration-s`; duration must be an integer multiple of the timestep.
An excessive timestep is rejected with the current pump-flow-dependent mixing limit.

The CLI displays simulated time, load, both commands, flow, pump head and differential
pressure, supply/return temperatures, requested cooling, and actual cooling. All physics
uses SI (K, W, J, kg, m, s, Pa); the CLI converts to °C, kW, and kPa. Each row describes
the interval that just ended: `time_s` is its end, temperatures are the resulting state
at that instant, and equipment values are observations used during the interval.

Optional retained proportional-control demo:

```bash
python -m services.simulator --demo-proportional --pump-command 0.8
```

Only the chiller request responds to supply temperature; pump speed remains fixed.
The controller retains its Phase 0 °C interface and configured bounds. It is not Phase 2.

## Deterministic acceptance experiment

```bash
python -m services.simulator --scenario acceptance --steps 240 --dt-s 1 --print-every 60
```

The scenario replaces the constant load/command arguments with these input stages:

| Elapsed interval (s) | Load (kW) | Pump speed | Chiller request | Purpose |
|---|---:|---:|---:|---|
| 0–60 | 300 | 0.8 | 0.6 | Baseline |
| 60–120 | 400 | 0.8 | 0.6 | Isolate increased load |
| 120–180 | 400 | 0.8 | 0.9 | Isolate increased cooling |
| 180 onward | 400 | 1.0 | 0.9 | Isolate increased flow |

At the default initial 9 °C supply / 13 °C return, return temperature rises from
13.235 °C at 60 s to 15.039 °C at 120 s. Increasing chiller action then reduces supply
from 9.828 °C at 120 s to 8.555 °C at 180 s. The final pump change raises flow from
16 to 20 kg/s without changing the 450 kW cooling request.

`SimulationSample(start_time_s, end_time_s, transition)` explicitly identifies each
interval `[start_time_s, end_time_s)`. Its `StepResult` contains `previous_state`, `inputs`,
`observations`, and `next_state`. Only supply/return temperatures belong to `PlantState`;
the evaporator outlet derives from the previous return temperature. A change at 60 s
first appears in the CLI row ending at 61 s for a 1 s step. Changes off the step grid apply at the next step start; no interpolation
or hidden integration substeps occur. Input-change rows print even between periodic rows.
The scenario cannot be combined with `--demo-proportional`.

The 4 °C chiller minimum limits active cooling, not the validity of every plant
temperature. Colder inlet water receives zero active cooling and passes unchanged,
preserving energy. No global 4 °C state rejection or heating clamp exists.

## Industrial controls demonstration

```bash
python -m services.simulator --scenario controls --print-every 200
```

This selects the complete 1230 s Phase 2 scenario. `--steps` or `--duration-s` can
explicitly shorten/extend it. Explicit `--heat-load-kw`, `--pump-command` and
`--chiller-command` are incompatible with this scenario and produce a parser error
because the scenario owns scripted load/control inputs. It starts the pump, proves flow, starts the chiller,
controls CHWS near 7 °C, rejects a 300→400 kW load change, trips on a legitimate MANUAL
zero-pump command, requires STOP/reset/restart, recovers and shuts down in sequence.
AUTO pump speed stays independently fixed at 0.8. During orderly shutdown, SEQUENCE
holds the last applied pump command if resolved flow is sufficient, otherwise uses
configured AUTO speed as fallback. An atomic MANUAL STOP with zero pump request cannot
remove required rundown flow; genuine circulation loss still trips during STOPPING.
The reusable equipment machine supports FAULTED, but only CH-01 currently has an
implemented trip source; modeled pump faults remain future work.

The cooling PID uses PV−SP error, Kp=0.3, Ki=0.003, Kd=0, bias=0.6, output [0,1] and
conditional-integration anti-windup. MANUAL takes normal command ownership and cannot
bypass safety. Chiller authority requires pump RUNNING, previous/current flow proof
and no hard trip. Control values are sampled at interval start; physical temperatures
in the CLI are interval-end values. Equipment states, mode, PID SP/PV/output, final
commands, flow and active alarms are visible. State/alarm/load changes print immediately.

See [CONTROLS.md](docs/CONTROLS.md) for equations, typed interfaces, timing, safety matrix,
mode transfer, alarm definitions, measured results and limitations. This original
controls demonstration remains unchanged by Phase 3.

## Industrial protocol service

```bash
python -m services.industrial_protocols
# Separate self-contained real-client acceptance demonstration (service stopped):
python -m services.industrial_protocols.demo
```

OPC UA defaults to `opc.tcp://127.0.0.1:4840/blackstart/`, namespace
`urn:blackstart:industrial`, with stable canonical-name string NodeIds and standard
data-change subscriptions. Objects group Plant, Equipment, Controls, Safety and System. Modbus TCP defaults to `127.0.0.1:1502`,
device ID 1 (P-101 VFD). The plant initially requests STOP. Six canonical request fields
are writable through OPC UA; Modbus writes manual pump speed at 40017 (wire address 16)
only. Plant RUN/reset remain OPC UA supervisory requests; P-101 has no coil area.
Telemetry stays read-only.

Both adapters share immutable canonical snapshots. Accepted writes enter the existing
`PlantControlRequest` path; Phase 2 still owns sequencing, modes, interlocks and final
physical commands. Source timestamps preserve simulation time; server timestamps are
wall time. Each completed canonical snapshot is materialized into OPC UA DataValues
for monitored-item notifications. ApplicationUri is `urn:blackstart:server`, ProductUri
is `urn:blackstart`; the information-model namespace is separate. The live service paces
only orchestration; deterministic physics is unchanged.
This is a local development server with anonymous plaintext protocols, not production
OT security. Phase 4 acquisition uses these external interfaces as described below.
See [PROTOCOLS.md](docs/PROTOCOLS.md) for every tag,
register, conversion, access rule, timestamp, quality and demo instruction.

## Read-only edge gateway

Start `python -m services.industrial_protocols` in one terminal, then:

```bash
python -m services.edge_gateway --duration-s 10 --print-every 20
```

The gateway subscribes to all 35 read-only OPC UA tags (250 ms publishing/sampling,
16 queued values per item, discard oldest) and polls P-101 inputs/status in two batches
at 1 s intervals. It never starts the plant or writes requests. Both sources emit the
same immutable telemetry schema with explicit protocol, canonical identity, units,
quality and receive UTC; native UA simulation source time is preserved, while Modbus
source time stays null. A bounded FIFO drops oldest with a counter; exact event replay
suppression retains dual-protocol observations. Independent reconnects rebuild sessions.

With the other service stopped, run the complete physics/controls/servers/gateway demo:

```bash
python -m services.edge_gateway.demo
```

It starts the plant through an independent demo driver, acquires both protocols, stops
and restarts each server, and proves the other source continues and acquisition resumes
without a gateway restart. See [EDGE_GATEWAY.md](docs/EDGE_GATEWAY.md) for the record
contract, configuration, quality, clocks, memory/replay limits and Phase 5 consumer API.
The separate Phase 5 pipeline below transports and persists this output.

## MQTT and durable telemetry history

```bash
# Requires independently configured PostgreSQL, Mosquitto and the industrial service:
# Supply BLACKSTART_POSTGRES_DSN through your environment.
python -m services.telemetry_pipeline --duration-s 30
# Publish existing committed backlog without acquisition:
python -m services.telemetry_pipeline --outbox-only --duration-s 10
```

The pipeline consumes Phase 4 records and atomically commits typed telemetry plus MQTT
outbox intent. It publishes schema v1 JSON to
`blackstart/v1/telemetry/pump/p101/flow/opcua` or `/modbus` (and corresponding canonical
tag paths), QoS 1, retain false. Source protocol, units, quality and native/receive clocks
survive. Database replay uses the existing event ID; MQTT delivery remains at least once.
No command topic, industrial write path or operator audit workflow is introduced.

A broker outage leaves committed events pending in PostgreSQL; recovery or service
restart resumes publication. A database outage uses bounded memory/drop accounting;
durability starts at database commit. History queries support tags, observed-time ranges,
latest observations, alarms and protocol provenance. TimescaleDB is unnecessary here.

With PostgreSQL 16 and Mosquitto installed, run as a non-root user:

```bash
python -m services.telemetry_pipeline.demo
```

This disposable lab runs the complete plant, edge, real database/broker and subscriber,
then restarts both sinks while the plant/gateway continue. Existing databases and brokers
are not modified. See [TELEMETRY_PIPELINE.md](docs/TELEMETRY_PIPELINE.md) and ADR-0006 for
configuration, migrations, typed schema, outage/replay/identity limits, query API and CI.
Phase 6 dashboards and metrics consume these existing contracts below.

## Standalone Grafana observability environment

With Docker Compose v2 installed:

```bash
docker compose -f observability/compose.yaml up --build -d
```

Open **http://localhost:3000/** for the read-only Plant Overview. Links lead to Controls
& Safety, Equipment & Process History, and Edge & Pipeline Health. Prometheus runs at
**http://localhost:9090/**. The included plant driver reuses the existing control/safety
scenario and then remains running for inspection; this is explicitly a simulated plant.
Both published web ports bind loopback. Grafana's dedicated PostgreSQL login can only
read typed telemetry history, and no dashboard or metric endpoint can issue plant commands.

Process trends use edge-observed UTC and stored quality. Signal age is separate from
source/session health; a stable OPC UA value is not automatically a disconnected source.
Prometheus monitors existing service snapshots, finite queues/drops, outbox backlog/age
and precisely defined commit/acknowledgement latencies. It does not duplicate process tags.

The original external-service CLI can expose metrics with `--metrics-port 9108`.
For the disposable native full-stack demonstration, supported environment/binary setup,
all metric/time/quality contracts and actual browser screenshots, see
[OBSERVABILITY.md](docs/OBSERVABILITY.md) and ADR-0007. No manual dashboard setup is required.

## Quality gates

```bash
ruff check .
mypy packages services
pytest
```

## Repository map

```text
.github/workflows/ci.yml
AGENTS.md
CONTEXT.md
ROADMAP.md
pyproject.toml
compose.yaml        # complete operator workstation
web/                # React, TypeScript and Vite operator frontend
docs/
  ARCHITECTURE.md
  DOMAIN_MODEL.md
  PHYSICS.md
  CONTROLS.md
  FAILURE_MODEL.md
  PROTOCOLS.md
  EDGE_GATEWAY.md
  TELEMETRY_PIPELINE.md
  OPERATOR_INTERFACE.md
  DEPLOYMENT.md
  SECURITY.md
  SAFETY_MODEL.md
  DECISIONS/        # architectural decisions for each phase
packages/
  domain/           # typed SI inputs, state, observations, transitions, and clock
  physics/          # pump.py, hydraulic_loop.py, chiller.py, chilled_water.py
  control/          # PID, equipment, models, alarms, plant controller, proportional demo
  protocols/        # canonical tags/runtime, static wire contracts and separate servers
  edge/             # network sources, normalized records, quality/health, dedupe and FIFO
  telemetry/        # canonical JSON/topics, typed SQL history, migrations, outbox and health
services/simulator/ # runner.py, controlled.py, scenarios.py, __main__.py
services/industrial_protocols/ # live orchestration, CLI and real-client demonstration
services/edge_gateway/ # read-only acquisition CLI and full-stack reconnect demonstration
services/telemetry_pipeline/ # read-only ingest/publish CLI and disposable real-service acceptance
services/observability/ # real Grafana/Prometheus acceptance, dashboard builder and demo plant
services/fault_lab/     # typed isolated fault scenarios and experiment evidence
services/digital_twin/  # owner checkpoints and detached comparisons
services/ai_investigator/ # allowlisted read-only diagnostic tools and validated evidence
services/operations/    # local authenticated supervisory owner, policy and audit
services/operator_ui/   # private workstation API and job artifacts
observability/ # Compose, checksummed native installer, provisioned Grafana JSON and Prometheus
packages/observability/ # service-only metrics, no process-tag or command authority
tests/unit/
tests/integration/  # real industrial protocols, services and workstation contracts
tests/e2e/          # Compose and Chromium workstation acceptance
```

See [CONTEXT.md](CONTEXT.md) for current truth, [PHYSICS.md](docs/PHYSICS.md) for equations,
parameters and limitations, and [ARCHITECTURE.md](docs/ARCHITECTURE.md) for boundaries.


## Phase 7 fault laboratory

Run `python -m services.fault_lab list` to see the scenario catalog. Try
`python -m services.fault_lab run --scenario hydraulic_restriction_trip` for the
same-scan circulation-loss trip and legitimate restart. The [fault laboratory guide](docs/FAULT_LABORATORY.md)
covers isolated network/pipeline experiments, evidence files and full-stack acceptance.

## Phase 8 digital twin

Run `python -m services.digital_twin demo` to compare a baseline, higher CHWS
setpoint and hydraulic restriction from one captured plant state. The demo verifies
exact replay and saves a checkpoint, aligned traces, comparison chart and report.
See the [digital twin guide](docs/DIGITAL_TWIN.md) for the CLI and Python API.

## Phase 9 read-only AI investigator

Ask the model about BlackStart history, controls and isolated forecasts with
`python -m services.ai_investigator ask "Why did CH-01 trip?"`. A disposable full-stack
scripted demonstration is available with `python -m services.ai_investigator demo`.
The investigator uses a dedicated historian reader, fixed tool schemas and validated
evidence references. See [configuration and acceptance](docs/AI_INVESTIGATOR.md).

## Phase 10 constrained AI operations

Run `python -m services.operations demo` for a local scenario with evidence-backed
recommendations, policy denials, a bounded setpoint adjustment, approved START/STOP,
and a hydraulic trip. The simulator owner records Phase 3 acceptance, Phase 2
application and physical outcomes in a command ledger. See the
[operator workflow and policy](docs/CONSTRAINED_AI_OPERATIONS.md).
