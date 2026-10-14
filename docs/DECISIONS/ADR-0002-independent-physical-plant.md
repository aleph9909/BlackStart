# ADR-0002 — Independent pump/chiller inputs and bounded two-node physics

## Status

Accepted for Phase 1. Supersedes ADR-0001's shared physical command and SI-derived
kW/°C plant interface; retains its domain/physics/control/service boundaries and Euler model.

## Context

Phase 0 proved deterministic orchestration but one command drove both flow and cooling.
Phase 2 must eventually control equipment independently without redesigning physics.
The physical model needs defensible flow and heat-transfer constraints, conservation,
and an explicit supported numerical range while remaining small and understandable.

## Decision

Use separate `PumpCommand` and `ChillerCommand` inside `PlantInputs`, with external load
and all physical quantities in SI. Solve a quadratic centrifugal-pump/system-curve
intersection in `physics/pump.py`. Keep intrinsic curve parameters in `PumpConfig`
and system resistance/fluid properties in separate `HydraulicLoopConfig`, composed
by `PlantConfig`. Calculate requested and flow/temperature-limited
ideal evaporator cooling separately in `physics/chiller.py`. Preserve the two perfectly
mixed inventories and explicit Euler energy balances in `physics/chilled_water.py`.

Return `StepResult(previous_state, inputs, observations, next_state)`. Dynamic
`PlantState` contains only supply/return temperatures at an instant. Separate
`EquipmentObservations` contains `PumpObservation` and `ChillerObservation` calculated
from the previous state for the interval. `SimulationSample` stores explicit start/end
times and that transition; inputs/observations apply to `[start_time_s, end_time_s)`,
with the previous state at the start and next state at the end.

Reject timesteps beyond the non-oscillatory passive-mixing bound. Do not borrow the
chiller minimum as a whole-plant state-validity bound. Colder entering water receives
zero active cooling and passes unchanged; heating it to the envelope would introduce
an external energy term and violate the current cooling-only model. Use flow-based
sensible-heat limits rather than
clamping temperature telemetry. Observe both requested and actual cooling and distinguish
evaporator leaving-stream temperature from the mixed supply inventory.

The default runner applies fixed independent commands; a scripted acceptance experiment
changes inputs one at a time. Retain the Phase 0 proportional controller only as an
optional chiller-only demo adapter outside physics. Add no new runtime dependencies.

## Alternatives

- Retaining a shared command would prevent independent future controls.
- Arbitrary flow scaling alone would hide the operating point and system resistance.
- Full hydraulic networks or a simulation framework add scope without a Phase 1 need.
- Removing thermal inventory and using only instantaneous `Q=m*c_p*Delta_T` loses inertia.
- Clamping node temperatures destroys the stated discrete energy balance.
- Adaptive substepping would obscure the supported explicit fixed-step contract.
- Implementing startup interlocks now would mix Phase 1 equipment physics with Phase 2.
- Mixing interval equipment values into end-of-step state would leave telemetry timing ambiguous.
- Owning system resistance in pump configuration would misclassify future hydraulic changes.
- Forcing already-cold outlet water up to the chiller minimum would invent unmodeled heat.

## Consequences

The physical API intentionally changes from Phase 0 and the initial mixed-state Phase 1 API;
all executable consumers and tests are migrated together. Pump head and evaporator limits are illustrative engineering
assumptions, not fitted equipment performance. Zero flow stops active cooling through
absence of transported heat. Equipment responds instantaneously; only inventories
carry thermal memory. Timesteps must satisfy the actual flow-dependent bound.

Phase 2 can generate the same two actuator commands. It must add controller behavior
and equipment protection explicitly rather than treat the evaporator envelope as an
implemented safety/control subsystem.
