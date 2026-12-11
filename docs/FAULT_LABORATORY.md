# Industrial fault laboratory

The laboratory runs BlackStart's existing chilled-water simulation and controller. It records
the injected condition, the resulting physical and control state, the canonical temperature
presentations, and observations that actually reached the edge gateway or durable pipeline.

## Run experiments

```bash
python -m services.fault_lab list
python -m services.fault_lab describe hydraulic_restriction_trip
python -m services.fault_lab run --scenario hydraulic_restriction_trip --seed 42
python -m services.fault_lab run --scenario full_stack --screenshots
```

Pass a JSON file path to `--scenario` to run a custom definition. Use `--output` to select
an evidence directory. Failed assertions or infrastructure errors exit with status 1.
Invalid CLI or scenario input exits with status 2. Each run uses a fresh experiment ID,
and each gateway uses its own acquisition run ID.

| Scenario | Injection and measured outcome |
| --- | --- |
| `baseline_normal` | Normal start and CHWS regulation |
| `pump_degradation` | Shutoff head derate changes flow, head and pressure, trips CH-01 and exercises latched recovery |
| `hydraulic_restriction_moderate` | Higher loop resistance reduces actual flow while cooling remains permitted |
| `hydraulic_restriction_trip` | Severe restriction causes same-scan cooling removal, then flow recovery, persistent latch and authorized restart |
| `chiller_capacity_derate` | Reduced rated capacity caps actual cooling despite rising PID demand |
| `high_thermal_load` | Additional external heat raises CHWR and CHWS, increases demand and qualifies the CHWS high advisory |
| `chws_sensor_bias` | Additive offset with GOOD quality |
| `chws_sensor_drift` | Linear offset measured from scheduled start |
| `chws_sensor_freeze` | Last available reported value remains fixed with GOOD quality |
| `chws_sensor_dropout` | Canonical value is null and UNAVAILABLE |
| `chws_sensor_noise` | Independent, seeded, bounded uniform noise |
| `chws_dropout_history` | Real OPC UA and edge propagate unavailable quality into PostgreSQL |
| `invalid_setpoint_rejection` | An invalid setpoint rejects the entire mixed write |
| `manual_low_flow_trip` | An accepted MANUAL request removes circulation and trips the chiller despite high requested cooling |
| `improper_fault_reset` | Reset with RUN held leaves the trip latched, followed by legitimate recovery |
| `conflicting_requests` | Two setpoint requests share a scan and the last accepted request wins |
| `opcua_disconnect_recover` | Stops the lab UA listener and observes peer Modbus reads and a fresh UA session and subscription |
| `modbus_disconnect_recover` | Stops the lab Modbus listener and observes peer UA readings and fresh polling |
| `opcua_publication_drop` | Skips OPC UA subscription publications while the session stays connected |
| `mqtt_outage_replay` | Stops lab Mosquitto, observes PostgreSQL commits and pending outbox records, verifies QoS 1 acknowledgements with the same event IDs |
| `full_stack` | Restriction, latched clearing, STOP/reset/START, biased CHWS, OPC UA restart and MQTT backlog recovery with Phase 6 evidence |

## Definitions and timing

The root object takes `id`, `steps`, `faults` and nonempty `checks`. Optional fields are
`dt_s` (default 1), `heat_load_w` (default 300000) and `infrastructure` (default
`none`, also `protocols`, `telemetry`, or `observability`). The built-in JSON files
provide executable examples. Checks have a `check` name and, where applicable, a `fault`
ID. Validation requires the corresponding fault kind and infrastructure.

Fault entries use `id`, `type`, `target`, `start`, optional typed `parameters` and
`end` for intervals. Category and the allowable target and parameter come from the
fault type. Parameters are finite and bounded. Noise optionally takes an integer `seed`.
Other noise streams derive their seeds from the experiment seed and fault ID. Scenario
files carry data only. Unknown fields, target or parameter names, duplicate IDs, empty
simulation windows, and overlapping intervals on the same target are rejected.

Simulation intervals are inclusive at start and exclusive at end. At scan index *i*,
elapsed time is *i* × *dt*. Expired faults clear first, then faults and one-shot requests
become due in scenario array order. Both transitions take place at the first matching
scan boundary. Operations submit existing intent and omit `end`. An accepted setting
persists until an operator request replaces it. Reset is consumed on its existing one-scan
path. The fixed-step clock, sample time, and PID timers keep their existing behavior.
Independent physical parameters and different temperature instruments can be combined.

Network start/end are wall-clock elapsed seconds after the owned acquisition stack is ready.
Listener shutdown, resubscription, health qualification, and QoS acknowledgement are
asynchronous. The ledger records the requested time, actual wall time and contemporaneous
simulation clock. A recovery can occur after the scheduled end while the lab obtains
outage evidence. Optional `after` references an earlier declared fault or operator action.
The network fault starts once its wall deadline and the prerequisite are satisfied. A
simulation prerequisite must have cleared, and a communication prerequisite must have
passed recovery checks. Waiting shifts the intended interruption duration forward.
Independent sources retain their existing backoff. Recovery checks
expect the peer industrial source to continue acquiring.

## Injection boundaries

- Physical faults apply one effective plant configuration before the scan. Pump degradation
  multiplies the pump's full-speed shutoff head by `head_factor`. Restriction multiplies
  the loop resistance by `resistance_factor`. The same quadratic operating point resolves
  same-scan proof and feeds the physical transition. The controller also retains its
  preceding-interval flow proof. Chiller degradation multiplies rated capacity by
  `capacity_factor`, retaining the evaporator drop, minimum leaving envelope and actual
  flow. `added_load_w` adds external heat through the existing plant input. Clearing
  restores baseline parameters without rolling back inventories, PID state or a trip latch.
- The temperature measurement boundary changes the reported value of the existing CHWS
  or CHWR tag. Bias, drift, freeze and noise can remain GOOD. A freeze captures the most
  recent available reported value, or the first true sample if none exists. Dropout uses
  canonical UNAVAILABLE and OPC UA BadNoData/Null. Source timestamps still represent the
  interval-end observation. The controller uses actual model state and its existing hard
  flow proof throughout.
- The lab opens fresh loopback listeners and, when requested, disposable PostgreSQL and
  Mosquitto processes and Phase 6 observability services. Disconnection affects only
  those handles. The limited OPC UA publication drop gates the lab's own scan publication
  calls. The existing session and ordinary reads remain available, and skipped notifications
  are not replayed. There is no packet manipulation or external endpoint parameter.
- Operational requests use the atomic `ProtocolRuntime.write` validation path. Simultaneous
  scenario writes use declared ordering. Real network writes keep arrival ordering and
  existing per-protocol semantics. Only `PlantController.step` produces final commands.

## Evidence

Artifacts are grouped by scenario and experiment run under `artifacts/fault-lab`.

| File | Evidence |
| --- | --- |
| `scenario.json` | Exact input definition |
| `manifest.json` | Scenario, experiment and acquisition IDs, seed, timestep, code version and source commit/worktree status, scan count and execution result |
| `fault_events.jsonl` | ID, target, category, type, parameters, SCHEDULED/ACTIVE/CLEARED/REJECTED, scheduled and actual clocks, outcome |
| `physical_trace.jsonl` | Complete interval and controller observations in SI with explicit simulation time |
| `reported_trace.jsonl` | Canonical temperature presentation and quality at every completed scan |
| `observed_trace.jsonl` | Actual edge envelopes with source, observed time, quality and event identity, plus identified recovery evidence |
| `assertions.json`, `report.md` | Per-check measured values, response and recovery, execution error if any, and PASS/FAIL |
| `grafana/` | Actual Phase 6 browser images when requested |

Protocol-only runs use local sockets. Telemetry scenarios require PostgreSQL 16 and
Mosquitto 2. Full-stack acceptance additionally requires the project's provisioned
Grafana and Prometheus. For native installation, browser support and environment
variables, see [OBSERVABILITY.md](OBSERVABILITY.md). In required-infrastructure CI,
pytest runs the full stack with actual screenshots and writes evidence under
`artifacts/observability/fault-lab` for the existing Actions artifact upload.

Dashboard checks execute the existing targets and verify that the history panel shows
reduced flow. PostgreSQL history retains the observed loss-of-flow interlock and exact
biased sensor envelope. Prometheus checks verify OPC UA and MQTT recovery and that
PostgreSQL stays healthy through the broker outage. Grafana and Prometheus have no
experiment control path. The privileged fault ledger stays local to the run.

Deterministic traces do not imply deterministic network delivery. Standard subscriptions
may coalesce samples. Modbus has no native sample timestamp. A missed industrial
notification is not a durable MQTT message. Only committed outbox messages are
eligible for QoS 1 replay, which can deliver duplicates without changing event IDs.
The lab models simulated equipment and lab-owned development services.

## Phase 8 checkpoint handoff

The owning deterministic experiment can export its baseline plant configuration,
active physical and pending physical/operator faults, seed and current scan state.
The twin restores the same scheduler and physical configuration logic. Active and
pending sensor faults and network-owned experiments are outside checkpoint schema 1.

See the [digital twin guide](DIGITAL_TWIN.md).

Acceptance waits for the finite prefix already accepted by the pipeline to reach its
PostgreSQL commit boundary. Live polling can continue during the history and dashboard
queries. The prefix check requires zero ingress drops.

## Browser integration

The [workstation](OPERATOR_INTERFACE.md#fault-scenarios) uses the same scenario
catalog, controlled scan and isolated protocol runner. Scenarios requiring disposable
PostgreSQL, MQTT or Grafana are available via the native integration or this CLI.
