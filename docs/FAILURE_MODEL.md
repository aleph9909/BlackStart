# Failure Model

## Phase 2 status

No fault-injection subsystem exists. The control layer detects actual modeled flow loss
and pump unavailability while the chiller is STARTING/RUNNING/STOPPING, immediately removes
capacity and latches the chiller FAULTED. The acceptance scenario produces flow loss
through a legitimate MANUAL zero-pump command; it does not fabricate telemetry or
motor faults. Restored flow alone cannot restart the chiller: STOP/reset and START
are required. Temperature high/low alarms are advisory abnormal process observations. The generic equipment machine supports
FAULTED, but P-101 has no implemented trip source; pump faults remain future work.

Equipment fault inputs, sensor failures and a configurable communications/physical
fault laboratory were outside Phase 2. Physical boundary tests and deterministic operator
scenarios are not claims that these fault classes have been implemented.

## Phase 4 communication recovery

The acquisition layer now handles actual connection failures: independent UA/Modbus
health, explicit COMMUNICATION_ERROR records, bounded retry, fresh UA resubscription
and resumed Modbus polling. Device exceptions remain distinct from transport loss.
Real integration tests and the full-stack demo stop and restart each server while
the other source continues. These are acceptance fixtures, not a configurable fault
injection framework. No sensor/physical faults, delay/reordering laboratory or MQTT
outage model is implemented. Missing disconnected-period data is not reconstructed;
bounded output overflow is measured by a drop counter. See EDGE_GATEWAY.md.

## Phase 5 sink recovery and durability

MQTT broker loss does not stop PostgreSQL ingest. Committed event/outbox transactions
survive service restart and resume QoS 1 publication when the broker returns. Failure
after PUBACK but before the database publication mark permits replay; no exactly-once
claim is made. Pending rows are not discarded on failure.

PostgreSQL loss leaves one current unconfirmed record plus a bounded ingress FIFO.
Drop-oldest overflow increments a counter; drain timeout separately counts unconfirmed
shutdown records. A lost commit acknowledgement can mean the event is already durable,
so retry uses idempotent event identity. After database recovery, fresh usable pool
connections persist queued records. Interrupted/error leases are terminated before reuse;
the known asyncpg protocol-state failure after server termination is classified narrowly
as connection loss. Data/schema/auth and unrelated programming failures still surface.

Acceptance uses real isolated PostgreSQL/Mosquitto processes for shutdown/restart,
concurrent ingest/publication recovery and actual publisher-process restart. This is
not a fault laboratory or sensor/physical-fault model. There is no indefinite durability
before PostgreSQL commit and no external hosted infrastructure dependency. See
TELEMETRY_PIPELINE.md for the queue, retry, identity and delivery limits.

## Phase 6 monitoring failures

Real service monitoring distinguishes source loss, database loss and broker loss using
existing acquisition/sink state. A sampled unknown backlog is NaN, not a false empty
queue. An apparently old constant UA value can coexist with a healthy session. Bad
numeric observations create chart gaps; missing/bad safety observations remain UNKNOWN.
A future outbox creation time under database/application clock skew yields unknown age.

The metrics exporter performs no SQL during scrapes. Background collection failures are
visible, bounded by existing connection/query timeouts, and do not change plant/control
or durable replay identity. Latency-observer exceptions are isolated and counted while
normal commit/publication progression continues. Grafana/Prometheus are read-only
consumers: their loss does not become a control request. Real four-service outage and
browser/query acceptance is required. Phase 7 uses the same monitoring stack.

## Phase 7 executable fault taxonomy

The lab can alter simulated hydraulic or cooling capability, external heat load, and
reported temperature. It can exercise existing request validation and isolate owned
industrial listeners or a disposable broker. Each experiment records injected, physical
and observed truth with their actual times. The lab's scope is described in the
[fault laboratory guide](FAULT_LABORATORY.md).

## Phase 8 fault continuation

A branch can inherit an active physical fault with a pending clearing transition.
Equipment latches and timers continue from the checkpoint. Exact capture rejects
active or pending sensor faults and network-infrastructure experiments.

See the [digital twin guide](DIGITAL_TWIN.md).

## Phase 9 diagnostic failures

The investigator preserves missing or degraded historian observations, stale receipt time,
and unavailable monitoring. Provider timeouts and invalid reports produce an incomplete
audit. Counterfactual similarity supports plausibility, and the Phase 7 fault ledger is
kept outside ordinary investigations. See [AI_INVESTIGATOR.md](AI_INVESTIGATOR.md).

## Phase 10 command uncertainty

Missing or stale authoritative state fails preflight. Request supersession, missing
scans, verification timeout or acknowledgement ambiguity can leave an attempt
UNKNOWN. Restart preserves its history without replay and requires reconciliation
before new commands. The operator's disposition is recorded independently of the
original outcome. See [Phase 10](CONSTRAINED_AI_OPERATIONS.md).
