# ADR-0001 — Phase 0 boundaries and deterministic two-node model

## Status

Accepted.

## Context

BlackStart begins from an empty repository but is intended to grow into a multi-layer industrial cooling-plant and physical-AI laboratory. Genesis needs enough structure to support later controls and protocol layers without pretending those layers already exist, plus deterministic physics a developer can inspect and defend.

## Decision

Phase 0 will use Python 3.12+, keep typed domain state in `packages/domain`, physical evolution in `packages/physics`, controller behavior in `packages/control`, compose them in `services/simulator`, inject time through `FixedStepClock`, model chilled water as two well-mixed thermal masses integrated by explicit Euler, use one bounded normalized command for aggregate flow/cooling only in this genesis slice, and avoid placeholder services or external infrastructure until their implementation phase.

## Alternatives considered

### One large simulator module

Rejected because it would conflate time, control, physics, and presentation.

### Random or scripted telemetry

Rejected because it would not create defensible physical relationships or useful invariant tests.

### Full hydraulic/chiller model immediately

Rejected because Phase 0 proves architecture and determinism rather than maximizing feature count. Detailed pump curves, pressure networks, chiller staging, and efficiency belong later.

### Immediate OPC UA or MQTT integration

Rejected because protocol boundaries should be built on a credible plant/control model rather than distract from the genesis slice.

## Consequences

Benefits are straightforward deterministic tests, separate control/physics concerns, a stable surface for later protocols, and visible assumptions. Costs are the unrealistic shared pump/chiller command, omitted hydraulics/transport delay, and explicit Euler timestep sensitivity.

Phase 1 should remove the shared-command simplification by modeling pump and chiller behavior independently.
