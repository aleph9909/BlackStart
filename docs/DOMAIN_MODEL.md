# Domain Model

## Implemented Phase 0 types

### `PlantInputs`

Exogenous process inputs for one physics step. Current field: `heat_load_kw`, a non-negative external thermal load in kilowatts.

### `NormalizedCommand`

Dimensionless command constrained to `[0.0, 1.0]`. The type rejects non-finite and out-of-range values. The controller further constrains output to configured hard bounds.

### `PlantState`

Observed physical state after a physics step: supply temperature (°C), return temperature (°C), aggregate water mass flow (kg/s), and aggregate cooling power (kW). The state rejects non-finite values and negative flow/cooling power.

### `SimulationSample`

One emitted observation containing simulation time, applied load, the Phase 0 shared normalized pump/chiller command, and the physical plant fields. The sample intentionally separates commanded value from observed process values.

## Implemented control concept

The Phase 0 controller has a supply-temperature setpoint, nominal bias command, proportional gain, and hard minimum/maximum command bounds. It does not yet model modes, interlocks, permissives, alarms, or controller state.

## Planned domain concepts

Equipment/sensor/actuator/tag identifiers, engineering-unit metadata, signal quality, event versus ingestion timestamp, equipment state, operating mode, alarms, setpoints, command results, interlocks, permissives, faults, authority levels, and approval requests are intentionally deferred until an executable subsystem needs them.
