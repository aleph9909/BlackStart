# ADR-0008 — Fault injection at owned model, measurement and service boundaries

## Status

Accepted for the Phase 7 implementation. Full acceptance is tracked in the roadmap.

## Context

The plant already has authoritative physics, a single controller, a canonical read model,
independent acquisition and a durable history/outbox. Scripted alarms would conceal
physical causality. Direct actuator writes or telemetry feedback could invalidate the
existing flow proof. A second plant runner would duplicate controller/physics ordering.

## Decision

Use the existing industrial scan for both standalone and networked lab runs. Select an
effective plant configuration before control evaluates the pump command. Both control
proof and physics use the plant's shared operating-point method. The scan carries the
existing plant inventories, equipment states and PID state forward. Restoring baseline
parameters removes the direct fault. Faulted equipment still requires STOP/reset/START.

Apply temperature faults during canonical projection after the completed scan. Restrict
the reporting callback to the two existing CHW temperature instruments. Keep source time
and the established UNAVAILABLE contract. Submit operator pulses through the same atomic
request bridge used by industrial adapters.

Schedule deterministic inputs by integer scan index and fixed dt. Schedule isolated
listeners and broker actions on elapsed wall time, recording actual transitions and
independent recovery observations. Use the real gateway and pipeline. A narrowly scoped
UA publication drop models lost updates without introducing packet injection. Store fault
truth in local run artifacts. Preserve existing dashboards, metrics and read-only grants.

## Consequences

Phase 2 trajectories are preserved without faults. Physical, reporting, and acquisition
evidence can differ and carry independent clocks and identities. Ordinary telemetry
receives no privileged fault metadata. Real service observations require compatible
native dependencies. Standard UA subscriptions cannot recover skipped updates and
transactional MQTT replay remains at least once. Alternate approaches based on actuator
overrides, a second hydraulic truth, synthetic alarms or fabricated client observations
were rejected because they would undermine safety or evidence.
