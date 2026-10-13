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
intersection in `physics/pump.py`. Calculate requested and flow/temperature-limited
ideal evaporator cooling separately in `physics/chiller.py`. Preserve the two perfectly
mixed inventories and explicit Euler energy balances in `physics/chilled_water.py`.

Reject timesteps beyond the non-oscillatory passive-mixing bound and initial temperatures
below the ideal evaporator envelope. Use flow-based sensible-heat limits rather than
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

## Consequences

The physical API intentionally changes from Phase 0; all executable consumers and tests
are migrated together. Pump head and evaporator limits are illustrative engineering
assumptions, not fitted equipment performance. Zero flow stops active cooling through
absence of transported heat. Equipment responds instantaneously; only inventories
carry thermal memory. Timesteps must satisfy the actual flow-dependent bound.

Phase 2 can generate the same two actuator commands. It must add controller behavior
and equipment protection explicitly rather than treat the evaporator envelope as an
implemented safety/control subsystem.
