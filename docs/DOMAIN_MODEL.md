# Domain Model

## Physical interfaces

All domain objects are frozen dataclasses. Physical quantities use SI; field suffixes
state units. There are no loose telemetry dictionaries.

| Type | Fields / responsibility | Validation |
|---|---|---|
| `NormalizedCommand` | Retained generic Phase 0 controller output | Finite fraction in [0, 1] |
| `PumpCommand` | `.value`: fraction of pump rotational speed | Inherits bounded fraction validation |
| `ChillerCommand` | `.value`: requested fraction of rated cooling | Inherits bounded fraction validation |
| `PlantInputs` | `heat_load_w`, `pump_command`, `chiller_command` | Nonnegative finite load; equipment command types cannot be swapped |
| `PumpState` | `volume_flow_m3_s`, `water_flow_kg_s`, `head_m`, `differential_pressure_pa` | Finite nonnegative observations |
| `ChillerState` | `requested_cooling_power_w`, `cooling_power_w`, `leaving_temperature_k` | Finite nonnegative powers, actual <= request, positive finite outlet if present |
| `PlantState` | `supply_temperature_k`, `return_temperature_k`, nested pump/chiller observations | Positive finite K; plant additionally enforces its equipment envelope |
| `SimulationSample` | `sim_time_s`, `inputs`, `state` | Finite nonnegative simulated end timestamp |

Commands remain independent even if low flow limits *actual* chiller cooling. Physics
never rewrites either command. `None` denotes no evaporator outlet observation at zero
flow; it does not fabricate a stream temperature.

Only node temperatures carry thermal memory. Equipment observations are recalculated
from commands/current temperatures each step, regardless of prior observed flow/power.
Their zero defaults describe an initial unobserved operating point, not a startup state.

## Orchestration interfaces

`SimulationConfig` holds the fixed step count/timestep, SI load and initial temperatures,
and typed default commands. `InputChange(start_s, inputs)` describes a piecewise-constant
experimental input. Schedules must begin at elapsed zero and strictly increase; an off-grid
change applies at the first subsequent interval start. An injected `SimulationClock`
must exactly match the configured timestep.

The existing controller retains its °C configuration and returns `NormalizedCommand`;
the optional simulator adapter converts that output to `ChillerCommand`. It is not
embedded in physical models and cannot modify pump speed.

## API evolution

Phase 1 intentionally replaces `PlantInputs(heat_load_kw=...)`, the shared physics
`command` argument, flat °C/kW `PlantState`, and flat sample observations. The physical
signature is now `plant.step(state, inputs, dt_s)`. Consumers use nested typed state and
SI fields; presentation performs explicit unit conversions.

Modes, alarms, interlocks, permissives, tag/sensor identities, quality, fault state,
protocol commands, authority, and approvals are deferred until their implementation phase.
