# Architecture

## Current Phase 1 boundaries

```mermaid
flowchart TD
    CLI["CLI experiments"] --> Runner["Simulator runner"]
    Clock["Injected fixed-step clock"] --> Runner
    Schedule["Typed load and actuator inputs"] --> Runner
    Demo["Optional proportional chiller demo"] --> Runner
    Runner --> Plant["ChilledWaterPlant.step"]
    Pump["Pump operating point"] --> Plant
    Chiller["Ideal evaporator capacity"] --> Plant
    Plant --> Transition["Before state, interval observations, after state"]
    Transition --> Runner
    Runner --> Samples["Timestamped samples and text output"]
```

Domain dataclasses are shared by the runner, physical equipment models and observations.
Dependencies point from `services/simulator` to `packages/{domain,physics,control}`,
from physics/control to domain, and from domain to the standard library. No package
imports the simulator; physics never imports control.

## Step order

1. Select the independently specified load, pump speed and chiller capacity request for
   the interval. A scripted experiment uses elapsed time relative to run start.
2. If explicitly requested, the retained Phase 0 controller replaces only chiller
   capacity request using the current supply temperature.
3. Solve the intrinsic pump curve against the separately owned hydraulic-loop system
   curve and validate the timestep at actual flow.
4. Compute chiller heat removal using this flow and the current return temperature.
5. Calculate signed internal thermal transport; advance both inventories by explicit Euler.
6. Return `StepResult(previous_state, inputs, observations, next_state)`. Advance the
   clock and emit `SimulationSample(start_time_s, end_time_s, transition)`.

Equipment models are algebraic and hold no hidden state. The thermal state is supplied
to each step and returned immutably inside the transition. `PlantState` holds only
the two temperatures; equipment behavior never becomes part of this dynamic state.
Phase 2 can generate the same `PlantInputs` without
rewriting physical equations. Reusing the old shared command is intentionally unsupported.

## Temporal meaning and hydraulic ownership

A sample represents `[start_time_s, end_time_s)`. Its transition's `previous_state`
exists at the start; `inputs` and `observations` describe the interval; `next_state`
exists at the end. The evaporator outlet calculation uses previous return temperature.
The CLI shows interval end time, interval equipment values and resulting temperatures;
those distinctions remain explicit in the underlying types.

`PumpConfig` defines shutoff head and pump-curve coefficient. `HydraulicLoopConfig`
defines system resistance, water density and gravity. `PlantConfig` composes both,
and `CentrifugalPump.operating_point(command, loop)` combines them without mutating
pump parameters. This is configuration ownership only; no valves or faults are added.

## Physical topology

A closed loop circulates supply water to the external load/return inventory, then through
the evaporator into the supply inventory. The same mass flow serves both inventories
and the evaporator; there is no bypass or secondary loop. Equal and opposite transport
terms preserve total modeled water energy. Pump head is an operating-point observation;
hydraulic/electrical energy is outside this thermal boundary.

Supply temperature is the mixed inventory temperature. Evaporator leaving temperature is
an instantaneous stream temperature before that mixing, so they need not be equal.
At zero flow no leaving stream is observed. Water entering below the chiller cooling
envelope passes unchanged with zero active cooling. Its equipment minimum is not a
whole-plant validity rule or protection action.

## Scope

No network interfaces or external infrastructure participate. Later control, protocol,
telemetry, database, fault, twin and AI boundaries remain future work in `ROADMAP.md`.
The scheduled input experiment introduces no equipment state machine.
