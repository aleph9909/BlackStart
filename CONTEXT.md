# CONTEXT.md

## Current phase

**Phase 1 — Physical plant is implemented.** This file describes what works now;
future capabilities belong in `ROADMAP.md`.

BlackStart runs a local deterministic chilled-water simulation with one external heat
load, one closed water loop, one algebraic centrifugal pump, one ideal chiller evaporator,
and two well-mixed thermal inventories. Python 3.12+, the fixed-step clock, proportional
controller, CLI, dependency-free runtime, development tooling, and CI are retained from
Phase 0. Phase 1 removes its shared pump/chiller physical command.

## Authoritative runtime

`python -m services.simulator` parses experiment settings and calls
`services.simulator.runner.run_simulation`. The runner selects independent `PlantInputs`
for each interval, optionally applies the retained proportional controller only to the
chiller request, calls `ChilledWaterPlant.step`, advances the injected clock, and emits
an immutable `SimulationSample`.

The physics package neither calls a controller nor reads wall-clock time. The default
run has fixed independent inputs. `scenarios.acceptance_schedule` supplies a four-stage
load/chiller/pump experiment; it is not equipment startup sequencing.

## Domain and units

`PumpCommand` and `ChillerCommand` are separate bounded `[0, 1]` types. `PlantInputs`
contains the external heat load in W and both commands. `PlantState` contains only supply
and return temperatures in K at one simulation instant. `PumpObservation` describes flow,
head and pressure; `ChillerObservation` describes requested/actual cooling and the
instantaneous evaporator outlet calculated from the previous return temperature.
`EquipmentObservations` groups these interval quantities. Outlet is `None` at zero flow.

`ChilledWaterPlant.step` returns `StepResult(previous_state, inputs, observations,
next_state)`. `SimulationSample(start_time_s, end_time_s, transition)` records that result
for `[start_time_s, end_time_s)`. The previous state is at the start; observations and
inputs apply to the interval; next state is at the end. CLI `time_s` displays the end,
with equipment values from the interval and temperatures at its end. CLI conversions
stay outside physics. No equipment values are embedded in dynamic `PlantState`.

These intentionally evolve Phase 0 interfaces and the initial Phase 1 mixed-state API;
there is no shared `step(..., command=...)` signature or ambiguous `sim_time_s` sample.

## Physical implementation

- `physics/pump.py` solves a quadratic centrifugal-pump curve against closed-loop
  quadratic resistance. `PumpConfig` owns only the intrinsic pump curve. Separate
  `HydraulicLoopConfig` owns system resistance, density and gravity; `PlantConfig`
  composes both. At full speed the default flow is 20 kg/s and head 20 m.
- `physics/chiller.py` computes requested rated capacity independently of pump speed.
  Actual cooling is limited by water flow, an 8 K maximum evaporator drop, and sensible
  heat above the illustrative 4 °C minimum evaporator leaving temperature. Inlet
  water already below this envelope passes unchanged with zero active cooling. The
  envelope never becomes a global lower validity bound for the thermal inventories.
- `physics/chilled_water.py` retains conservative two-node explicit Euler balances:
  `dE/dt = Q_load - Q_cooling`. Internal transport cancels.
- The allowable step is `dt <= 1 / [m_dot (1/M_s + 1/M_r)]` when flow is nonzero.
  At full default flow this is 12.5 s; default timestep is 1 s. Excessive steps are
  rejected. Dynamic temperatures must be positive finite K, independently of the
  chiller setting; no additional global supported-temperature bound is introduced.
- Temperature telemetry is not clamped. From initial inventories at/above the chiller
  minimum, its cooling envelope and the timestep bound preserve that lower value.
  Colder initial water is also accepted and conserves energy without artificial heating.

## Control truth

The retained bounded proportional controller remains in `packages/control`. The optional
`--demo-proportional` runner adapter converts SI temperature to its existing °C interface
and converts its output to `ChillerCommand`. It never adjusts pump speed. There is no
PID, differential-pressure controller, sequencing, alarms, permissives, interlocks, or
manual/auto logic. The chiller envelope is an ideal equipment heat-transfer assumption,
not a simulated PLC protection decision.

## Verification

Tests cover identical input-sequence repeatability, simulation time, separate actuation,
pump/system-curve intersection and affinity behavior, increased hydraulic resistance,
chiller zero action and flow/temperature limits, thermal directionality, balanced
steady state, signed passive mixing, single- and multi-step energy conservation,
unequal inventory sizes, Euler convergence, supported timestep boundaries, lower-envelope
preservation for initially warm water, below-envelope initial states and passive cold
passage, hydraulic-configuration ownership, pre-step observation derivation, explicit
interval boundaries/state continuity, invalid inputs, retained controller bounds, and
CLI signals/errors.

## Known limitations

The illustrative coefficients and equipment envelope are not calibrated to a real
plant. There is no transport delay, dynamic pump inertia, static lift, pressure network,
valve, condenser, ambient term, pump heat, COP/electrical-energy accounting, fluid-property
variation, boiling/freezing model, sensor behavior, or fault injection. Constant-property
water is a learning approximation, not a validated wide-temperature-range model.
Algebraic observations describe the just-completed interval and live separately from
the dynamic before/after states. Absolute-positive-K validation is mathematical domain
validation, not evidence of liquid-water validity across that full range. All samples are retained in memory.

No protocol, edge service, message bus, persistence, observability service, digital twin,
AI system, approval workflow, hardware, frontend, or deployment infrastructure exists.

## Next task

Phase 2 should first add a deterministic chiller supply-temperature PID using the existing
`ChillerCommand` interface, with pump speed held independently fixed. Establish response,
saturation, anti-windup, and timestep tests before adding sequencing or other controls.
