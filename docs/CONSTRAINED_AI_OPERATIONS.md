# Phase 10 · Constrained AI operations

Phase 10 governs supervisory requests in a local BlackStart simulation. The model
produces one structured recommendation or abstains. The owner stores an immutable
proposal with an application UUID, a Phase 9 investigation digest, evidence IDs,
acquisition-run UUID, plant instance UUID and expiry. Policy eligibility is computed
from a fresh authoritative scan. The operator triggers execution as a separate step.

| Operation | Tier | Eligibility and authority |
| --- | --- | --- |
| Diagnose and forecast | 0 | Phase 9 read-only tools and detached Phase 8 branches |
| Adjust CHWS setpoint | 1 | Bounded automatic authorization in `BOUNDED_AUTO` |
| Submit START | 2 | Both devices OFF in AUTO, with exact local operator approval |
| Submit STOP | 2 | Both devices RUNNING in AUTO with normal flow, with exact local operator approval |
| Reset, MANUAL, overrides and safety configuration | Prohibited | Outside the Phase 10 vocabulary |

Tier 1 permits 6.5–9.0 °C with a maximum step of 0.5 °C. The plant must be in AUTO
with both devices RUNNING under AUTO ownership, normal permissives, clear alarms
and no hard interlock. Twenty consecutive scans must keep CHWS within 0.25 °C of
setpoint with a span of at most 0.1 °C. The most recent scan must be at most two
monotonic seconds old. Limits allow four reserved adjustments per owner session,
at least 60 monotonic seconds and 60 completed scans apart, and at most 1.0 °C of
cumulative absolute movement in 600 monotonic seconds. Reservations consume budget
conservatively, including uncertain outcomes. The envelope is a simulation policy.

The owner starts in `PROPOSAL_ONLY`. `enable-approved` enables human-approved START
and STOP. `enable-auto` enables those actions and bounded automatic authorization
for setpoints. `disable-auto` revokes automatic authority. `disable` revokes all
Phase 10 authority. Mode changes invalidate pending approvals. Accepted requests
continue through Phase 2, and a disable action issues no physical command. RESET
remains outside Phase 10. A trip stays latched until the existing Phase 2 recovery
sequence is completed through an independent operator path.

## Local operating sequence

Run the simulation owner with a private directory on Linux. It starts at STOP with
read-only OPC UA and Modbus listeners bound to 127.0.0.1. The usual Phase 3 service
continues to expose its development request interfaces. Keep them separate. The
Phase 10 gateway owns its own local simulated plant and has no remote endpoint
configuration.

```bash
python -m services.operations serve
python -m services.operations status
```

Run Phase 4 acquisition and the Phase 5 pipeline against those loopback listeners.
The trusted operator binds the resulting acquisition run to this owner with
`python -m services.operations bind-source RUN_UUID`. The run binding is a trusted
local operator attestation about which read-only acquisition is attached to this
plant. Rebinding expires unexecuted proposals. Use a separate analyst account for
the investigator, with the Phase 9 reader role and the provider credential. The
owner can read the investigation directory. Place only trusted application-produced
Phase 9 artifacts there. The analyst needs no access to the owner directory or socket.

```bash
python -m services.ai_investigator ask --source-run RUN_UUID "Is there sufficient evidence to recommend starting?"
python -m services.operations recommend --investigation INVESTIGATION_UUID --output proposal.json "Evaluate this supervisory request"
python -m services.operations register proposal.json
python -m services.operations enable-approved
python -m services.operations inspect --action-id ACTION_UUID
python -m services.operations approve --action-id ACTION_UUID --digest REVIEWED_PROPOSAL_DIGEST
python -m services.operations execute --action-id ACTION_UUID
python -m services.operations audit --action-id ACTION_UUID
```

The recommended action must fit the current equipment state. For a setpoint change,
use `enable-auto` and `execute` after registration. The authorization is automatic for
an eligible setpoint. Execution starts only on the separate execute call. The
`status` and `proposals` commands expose lifecycle totals and current records.
`deny --action-id ACTION_UUID` records an operator denial. Use
`reconcile --action-id ACTION_UUID --note "observed evidence"` to release the hold
after reviewing an unknown outcome. The original outcome remains UNKNOWN.

The private directory, socket mode 0600 and Linux `SO_PEERCRED` authenticate the
owner UID. Approval records name that UID and bind the exact reviewed digest, action,
target, value, owner instance, safety context and policy epoch. The lifetime is at
most 60 seconds. Proposals expire after five minutes. Both use UTC for the audit and
monotonic deadlines for enforcement. Processes running under the owner UID or a
privileged account are trusted. The CLI authenticates an account and cannot establish
human presence or an organization-wide operator identity. The recommendation
workflow has no tools and requires neither the socket nor the ledger.

## Preflight, submission and outcome

The owner combines the completed authoritative control/physical sample, its monotonic
capture time, canonical values and current pending request. Unavailable or inconsistent
required values fail closed. Equipment/safety or ownership transitions change the
operating context. Every accepted Phase 3 request increments a runtime revision,
including an operator reasserting the same value. A changed revision expires the
proposal's operating context and the Phase 3 writer compares revisions under its
lock. START checks only permissives applicable while stopped. Phase 2 independently
proves circulation before cooling starts. The gateway never commands an actuator.

Final revalidation, durable reservation and synchronous submission occur in one
owner event-loop turn at a completed scan boundary. The action UUID is the sole
execution input. The request is exactly `request.run` or `control.chws.setpoint`.
Acknowledgement establishes request acceptance. Observations separately establish
controller application and physical achievement. Setpoint verification requires five
consecutive scans within 0.15 °C after a directional CHWS response. START observes
pump STARTING, proven circulation during chiller STARTING, and both devices RUNNING.
STOP observes cooling removal with retained circulation, pump rundown, then OFF
with zero flow. Limits are 40 scans for equipment sequences and 650 for temperature
response, with a separate 60-second monotonic deadline. Observed interlocks or
missing permissives may prevent achievement. Missing scans, supersession, a wall
timeout or lost acknowledgement produce UNKNOWN and require reconciliation.

The version 1 SQLite ledger uses WAL, full synchronization and one owner lock.
It persists proposals, decisions, approvals, attempts and separate observations.
Unique original intents prevent repeat registration within an investigation.
A transaction consumes approval and reserves a single attempt per proposal. A
crash across the request and acknowledgement boundary can leave an ambiguous
attempt. On restart pending attempts become UNKNOWN, outstanding proposals expire,
and the owner returns to proposal-only. There is no automatic replay across SQLite
and the simulator. The audit remains distinct from PostgreSQL telemetry and MQTT.
Local storage provides durability and traceability within the operator trust
boundary. Retain the database and investigation artifacts together for review.
Export or rotate the ledger after stopping the owner under the local retention policy.

Historian, monitoring and model availability affect new recommendations. A retained
historical value cannot replace missing live proof. Once registered, an operation
uses completed owner scans independently of PostgreSQL, Prometheus and industrial
network reads. The operator status and audit are read-only views over lifecycle data.
This design assumes a trusted host and a private operator UID. Production identity,
tamper-evident records, network segregation and hardware interlocks are future work.

## Acceptance

```bash
python -m services.operations demo --output artifacts/operations
pytest tests/unit/test_operations_policy.py tests/integration/test_operations_gateway.py
```

The scripted adapter exercises the same structured-output validator as the optional
OpenAI path. The demo acquires real local OPC UA observations, runs Phase 9 validation,
then exercises request acceptance, physical setpoint response, approval-gated STOP
and START, arbitration, hydraulic restriction, a latched trip and ambiguous restart.
Phase 10 artifacts include the manifest, investigation evidence, policy and approval
records, scan observations, execution results and the underlying SQLite ledger.
GitHub Actions runs the operator socket integration and retains the audit artifacts.

## Browser review

Phase 11 can display proposal, mode, policy and verification records from a consistent
SQLite export. The primary workstation simulation and the Phase 10 owner have separate
identities. Follow the [export procedure](SECURITY.md#phase-10-export) to publish the
copy. The local operator CLI continues to handle authorization and execution.
