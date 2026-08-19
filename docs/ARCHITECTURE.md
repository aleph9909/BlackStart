# Architecture

## Current Phase 0 architecture

```mermaid
flowchart LR
    CLI["CLI<br/>python -m services.simulator"]
    Runner["Simulator Runner<br/>services/simulator"]
    Clock["FixedStepClock<br/>packages/domain"]
    Controller["Bounded Proportional Controller<br/>packages/control"]
    Plant["Two-Node Chilled-Water Model<br/>packages/physics"]
    Types["Domain Types<br/>packages/domain"]
    Output["Deterministic Samples / Text Output"]

    CLI --> Runner
    Runner --> Clock
    Runner --> Controller
    Controller -->|"NormalizedCommand"| Plant
    Runner -->|"PlantInputs"| Plant
    Plant -->|"PlantState"| Runner
    Types -.-> Runner
    Types -.-> Controller
    Types -.-> Plant
    Runner --> Output
```

## Authoritative execution order

For each fixed simulation step: read current supply temperature, compute a bounded normalized command, advance plant physics by exactly the clock timestep, advance the fixed-step clock, and emit a `SimulationSample`. The plant does not call wall-clock time and does not contain hidden control decisions.

## Dependency direction

```text
services/simulator -> packages/control
services/simulator -> packages/physics
services/simulator -> packages/domain
packages/control -> packages/domain
packages/physics -> packages/domain
packages/domain -> standard library only
```

No package depends on the simulator service.

## Current physical boundary

```text
external heat load
        |
        v
  [return thermal mass]
        |
   pump-driven flow
        |
        v
  [supply thermal mass] <--- aggregate chiller heat removal
        |
        +------------------------------> recirculates conceptually
```

There is no pressure network, protocol server, edge gateway, message bus, database, or AI service in the runtime.

## Planned boundaries

Later phases are expected to add control state machines, industrial protocols, edge telemetry, MQTT, persistence, observability, fault injection, counterfactual simulation, and constrained AI operations. These remain roadmap items until source and tests exist.
