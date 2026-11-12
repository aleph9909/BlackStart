# ADR-0009 — Detached authoritative checkpoints for counterfactual execution

## Context

Observed tags and historian records omit PID memory, equipment timers, alarm state,
flow proof and pending intent. A forecast from partial observations cannot prove exact
continuation. An execution API holding a reference to the original runtime would also
carry unnecessary command authority.

## Decision

Extract the existing synchronous controlled scan from the transport service. The
scan owner exports its immutable physical and control state, exact clock, effective
configuration and an atomic pending-request snapshot after publication. Phase 7
exports baseline configuration and its active and pending deterministic fault schedule.

Restore a fresh local scan and request bridge per branch. Reuse Phase 7 scheduling
and effective configuration and preserve existing validation, physical equations and
safety authority. Evaluate branches using only a detached checkpoint and bounded
declarative data. Write evidence under the forecast's own execution identity.

Serialize explicit versioned JSON. Hash the deterministic state/configuration and
the full envelope separately. Require the captured controller timestep and supported
model version. Verify replay against uninterrupted operation and a separate process.

## Consequences

There is one synchronous scan for the live industrial service, Phase 7 and Phase 8.
Branch requests can change only their own future intent. There is no transport or
historian dependency in the branch execution import graph. The report compares
actual model outcomes at identical simulated times.

Exact restoration is limited to supported authoritative captures. Active or pending
sensor faults and network-owned experiment state require additional serialization
contracts. Historical telemetry remains an observation layer. Phase 9 investigation
and Phase 10 actuation remain future milestones.
