# CONTEXT.md

## Current phase

**Phase 0 — Genesis is implemented.**

This document describes repository truth only. Future architecture belongs in `ROADMAP.md`.

## What BlackStart does today

BlackStart currently runs a deterministic, fixed-step simulation of a deliberately simplified chilled-water loop. The implemented vertical slice contains typed domain objects, a fixed-step simulation clock, a two-node chilled-water thermal model, a bounded proportional controller, a simulator orchestration service, a CLI invoked with `python -m services.simulator`, unit tests, lint/type-check/test quality gates, and GitHub Actions CI.

## Authoritative runtime path

```text
CLI
  -> services.simulator.runner
      -> FixedStepClock
      -> BoundedProportionalController
      -> ChilledWaterPlant.step
      -> SimulationSample
  -> deterministic text output
```

No network service or external infrastructure participates in Phase 0.

## Implemented components

### Domain — `packages/domain`

Defines and validates `PlantInputs` in kW, `NormalizedCommand` in `[0, 1]`, `PlantState` in °C/kg/s/kW, and `SimulationSample` with simulated timestamp plus plant/control observations.

### Simulation time — `packages/domain/clock.py`

`FixedStepClock` advances by an explicit positive timestep. Plant physics never queries wall-clock time.

### Physics — `packages/physics`

`ChilledWaterPlant` uses explicit Euler integration over two well-mixed water nodes. The return-side thermal mass receives the external heat load; the supply-side thermal mass receives chilled return flow and chiller heat removal. Pump flow and chiller capacity are both proportional to the same normalized Phase 0 command.

The modeled whole-loop energy relationship is `dE_stored/dt = Q_load - Q_cooling`. See `docs/PHYSICS.md`.

### Control — `packages/control`

`BoundedProportionalController` compares supply temperature with a target and adjusts a shared normalized pump/chiller command. It is intentionally not a PID controller.

### Simulator service — `services/simulator`

Owns orchestration only. It composes the clock, controller, and plant without moving controller behavior into the physics package.

## What is simulated

- one external thermal load;
- one supply thermal mass;
- one return thermal mass;
- one aggregate pump-flow relationship;
- one aggregate chiller-cooling relationship;
- one shared bounded control command.

## What is not implemented

There is no independent pump/chiller model, pressure or hydraulic network, valves, towers, heat exchangers, equipment state machine, PID control, sequencing, alarms, interlocks, permissives, manual/auto mode, OPC UA, Modbus TCP, edge gateway, MQTT, PostgreSQL/TimescaleDB, observability infrastructure, fault injection, digital-twin state cloning, AI investigation or actuation, human approval workflow, frontend, or Docker Compose infrastructure.

## Interfaces

The only user-facing interface is the local CLI. There are no HTTP or industrial-protocol interfaces.

## Testing truth

Unit tests cover deterministic repeatability, heat-load directionality, cooling-command directionality, modeled energy conservation, non-negative flow, finite temperatures and flow, controller hard bounds, and deterministic clock advancement.

## Major known limitations

- A single command drives both pump flow and chiller cooling power; real plants control these independently.
- Both loop sections are perfectly mixed lumped thermal masses.
- Piping transport delay, pressure drop, pump curves, valve characteristics, heat losses, ambient conditions, chiller part-load efficiency, and electrical consumption are omitted.
- Explicit Euler is adequate for the current one-second nominal timestep and model parameters, but no general stability guarantee is claimed.
- The controller is proportional-only and uses a fixed nominal bias.
- No sensor noise, quality state, communications behavior, or fault state exists yet.

## Next engineering task

Phase 1 should deepen the physical plant without adding protocols or AI. The recommended next slice is to separate pump flow from chiller cooling and introduce a credible hydraulic/thermal chilled-water loop with independently documented equipment parameters and invariants.
