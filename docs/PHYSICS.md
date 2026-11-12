# Phase 1 Physics

## Purpose and system boundary

This deterministic equation-based learning model represents one closed chilled-water
loop, one external nonnegative heat load, one pump, one chiller evaporator, and supply /
return water inventories. It is not design-grade or calibrated to specific equipment.

Both inventories are perfectly mixed lumped water masses, `M_s` and `M_r`, at `T_s` and
`T_r`. Their masses stay constant: the same flow enters and leaves each. The load adds
heat to return water; the evaporator removes heat from water leaving the return inventory
before that stream enters the supply inventory. The pump circulates the same flow
through the entire loop. Condenser rejection, compressor electricity, pump dissipation,
ambient exchange, and pipe heat losses are outside the modeled thermal boundary.

## Internal units

Temperature K, temperature difference K, water mass kg, density kg/m³, volume flow m³/s,
mass flow kg/s, head m, differential pressure Pa, specific heat J/(kg·K), power W = J/s,
stored energy J, time s. CLI °C = K − 273.15; kW = W/1000; kPa = Pa/1000.

## Pump operating point

`u_p` is normalized rotational speed, independent of chiller command. Define volume flow
`q`, full-speed shutoff head `H_0`, pump-curve coefficient `a`, and system resistance `R`.
`PumpConfig` owns `H_0` and `a`; separate `HydraulicLoopConfig` owns `R`, water density
and gravity. `PlantConfig` composes them; the operating-point method explicitly takes
the hydraulic configuration alongside speed. A system-resistance change does not mutate
the intrinsic pump curve:

```text
H_p(q, u_p) = H_0 * u_p² - a * q²
H_system(q) = R * q²
q = u_p * sqrt[H_0 / (a + R)]
m_dot = rho * q
H = R * q²
Delta_p = rho * g * H
```

Both `a` and `R` have units s²/m⁵, so `a*q²` and `R*q²` are heads in m. All coefficients
are positive. The operating point is the positive pump/system intersection; at zero
speed it is zero flow/head/pressure. With fixed resistance, flow scales linearly with
speed and head with speed squared. Raising resistance reduces flow at fixed speed.

This is an ideal quasi-steady centrifugal pump. There is no static lift in the closed
loop, and hydrostatic pressure is not differential pump head. The quadratic curve is a
chosen learning approximation, not a manufacturer performance fit. Speed-dependent
curve scaling follows the recognizable centrifugal-pump affinity relationships described
by [KSB's pump affinity reference](https://www.ksb.com/en-global/centrifugal-pump-lexicon/article/pump-affinity-laws-1117584).
Applicability assumes constant density, comparable operating conditions and no cavitation.
No shaft/electrical power or hydraulic heat is calculated.

## Independent chiller evaporator

`u_c` requests a fraction of rated thermal capacity `Q_rated`; it never commands pump speed.
At the previous state's return temperature, define the usable evaporator drop and
actual heat removal:

```text
Q_request = u_c * Q_rated
Delta_T_usable = min(Delta_T_max, max(0, T_r - T_min))
Q_cooling = min(Q_request, m_dot * c_p * Delta_T_usable)
T_evaporator_out = T_r - Q_cooling / (m_dot * c_p)   [m_dot > 0]
```

At zero flow, actual cooling is zero and outlet temperature is `None` because no leaving
stream exists. The request remains observable even when actual cooling is limited.
Zero chiller command produces zero active cooling at every flow.

The illustrative maximum drop is an effective heat-transfer envelope. `T_min` is an
ideal 4 °C lower leaving-temperature envelope for active cooling. It is not a thermostat
target, simulated compressor
trip, flow permissive or PLC freeze-protection interlock. Real equipment limits and
protection must be modeled separately in later controls/equipment work.

The cooling-only chiller does not heat water already below `T_min`. For a colder inlet,
`usable_drop = 0`, actual cooling is zero, and the outlet equals the inlet. Thus:

```text
min(T_r, T_min) <= T_evaporator_out <= T_r
T_r >= T_min  =>  T_evaporator_out >= T_min
T_r < T_min   =>  Q_cooling = 0, T_evaporator_out = T_r
```

An unconditional outlet floor would require either rejecting cold water or supplying
unmodeled heat. Neither is implemented. `T_min` is not a global validity bound for
supply/return inventories; their domain requires positive finite K independently of
chiller configuration. No new supported-temperature restriction is introduced. This
mathematical domain does not validate constant-property liquid water at extreme temperatures.

The evaporator stream relation is the standard sensible-heat relationship
`Q = m_dot*c_p*Delta_T`. [EnergyPlus's chiller engineering reference](https://energyplus.readthedocs.io/en/v26.2.0/guides/engineering-reference/14.3-chillers.html)
uses this relation for entering/leaving water temperatures. BlackStart intentionally
omits its performance curves, electrical-power, cycling and plant-control machinery;
its simple bounds and parameter choices are project assumptions, not copied equipment data.

Evaporator outlet temperature is distinct from the mixed supply inventory temperature.
A rise in pump flow can increase actual cooling when flow-limited, but cannot change
`u_c` or `Q_request`. This is physical interaction, not coupled actuation.

## Thermal balances and inertia

Define signed internal transport:

```text
Q_transport = m_dot * c_p * (T_r - T_s)
M_r * c_p * dT_r/dt = Q_load - Q_transport
M_s * c_p * dT_s/dt = Q_transport - Q_cooling
```

The return inventory is heated by the external load and exchanges circulated energy
with the supply inventory. The supply balance is equivalently
`M_s*c_p*dT_s/dt = m_dot*c_p*(T_evaporator_out - T_s)` when flow is nonzero.
The water inventories supply thermal inertia, while pump/chiller responses are algebraic.
Transport is allowed to be negative when supply is warmer than return.

At fixed flow and return temperature, increased cooling lowers the supply rate.
At fixed state and actuation, increased load raises the return rate. A steady thermal
state requires `Q_load = Q_cooling = m_dot*c_p*(T_r - T_s)`; insufficient actual cooling
increases total stored energy, even if individual node temperatures respond differently.

## Whole-loop energy conservation

Using a fixed temperature reference `T_ref`:

```text
E = c_p * [M_s*(T_s - T_ref) + M_r*(T_r - T_ref)]
dE/dt = Q_load - Q_cooling
Delta_E = (Q_load - Q_cooling) * dt
```

The transport terms cancel exactly in the mathematical model. Tests check the discrete
balance for unequal masses, zero/nonzero flow, capacity-limited cooling, multiple
commands/timesteps, and cumulative evolution. Floating-point temperature subtraction
introduces roundoff; short-step conservation tests allow 1 microjoule and the cumulative
case 10 microjoules. No conservation of omitted electrical/hydraulic/condenser systems
is claimed.

## Numerical integration and supported steps

Explicit Euler uses old temperatures and interval-constant inputs:

```text
T_next = T_old + dt * (dT/dt)_old
lambda = m_dot * (1/M_s + 1/M_r)
dt_max = 1 / lambda                          [m_dot > 0]
```

For passive mixing, the node temperature difference evolves as
`D_next = (1 - lambda*dt)*D_old`. Enforcing `dt <= dt_max` prevents oscillatory overshoot
of this passive mode; it is stricter than Euler's linear stability bound `2/lambda`.
At zero flow there is no transport timestep restriction, though load-driven explicit
steps can still be inaccurate for large durations. Non-finite/nonpositive timesteps
are always rejected. No adaptive substeps or hidden telemetry clamps are applied.

The same bound ensures both `m_dot*dt/M_s` and `m_dot*dt/M_r` are at most one. Return's
update is a convex mixture of old node temperatures plus nonnegative load. Supply's
update is a convex mixture of its old temperature and the evaporator outlet. If both
initial inventories are at/above `T_min`, this preserves that lower value without
clamping temperature telemetry. More generally the lower bound is the minimum of
`T_s_initial`, `T_r_initial` and `T_min`; already-colder initial water is accepted and
is not artificially heated to the equipment envelope. The balances still conserve
energy. Non-finite domain observations are rejected rather than invented.

The bound is a monotonicity safeguard, not an accuracy guarantee for stiff forcing or
arbitrary parameters. Use smaller steps and convergence checks. Tests compare passive
mixing against `D(t) = D(0)*exp(-lambda*t)` and verify errors decrease with smaller steps.

## State transition and observation timing

`PlantState` stores only the two inventory temperatures at an instant. `step` computes
`EquipmentObservations` from that previous state and interval inputs, then integrates
using those exact flow/cooling values. It returns:

```text
StepResult(previous_state, inputs, observations, next_state)
SimulationSample(start_time_s, end_time_s, transition)
```

Inputs and algebraic observations describe `[start_time_s, end_time_s)`. Previous state
is at the start; next state is at the end. Evaporator outlet temperature is computed
from previous return temperature, not next return temperature. No equipment values
are embedded in dynamic state. The CLI displays interval end time, resulting temperatures
and the interval equipment observations. The next interval recomputes observations.
Physics does not own or read a clock; the runner attaches both simulation timestamps.

## Default parameters and rationale

| Parameter | Value | Source / rationale |
|---|---:|---|
| `c_p` | 4186 J/(kg·K) | Conventional constant liquid-water approximation; retained Phase 0 value in SI |
| `rho` | 1000 kg/m³ | Rounded water density; ignores temperature dependence |
| `g` | 9.81 m/s² | Conventional rounded gravitational acceleration |
| `H_0` | 30 m | Illustrative pump shutoff head |
| `a` | 25,000 s²/m⁵ | Chosen with resistance to retain 20 kg/s full-speed flow |
| `R` | 50,000 s²/m⁵ | At 0.020 m³/s gives 20 m operating head |
| `Q_rated` | 500,000 W | Retained Phase 0 illustrative cooling capacity |
| `Delta_T_max` | 8 K | Illustrative evaporator transfer envelope; no manufacturer fit |
| `T_min` | 277.15 K (4 °C) | Illustrative ideal leaving-temperature envelope |
| `M_s`, `M_r` | 500 kg each | Retained illustrative water inventories |
| Default load | 300,000 W | Retained demonstration load |
| Default `u_p`, `u_c` | 0.8, 0.6 | 16 kg/s flow, 300 kW request, independent fixed inputs |
| Initial `T_s`, `T_r` | 282.15, 286.15 K | 9 / 13 °C start, retained Phase 0 temperatures |
| Default `dt`, duration | 1 s, 240 s | Resolves four one-minute acceptance stages |

At full speed: `q = 0.020 m³/s`, `m_dot = 20 kg/s`, `H = 20 m`, and `Delta_p = 196,200 Pa`.
The default passive mixing step limit is 12.5 s at full speed and 15.625 s at speed 0.8.
At 300 kW and 16 kg/s, balanced supply/return difference is about 4.479 K.

## Limits and deferred work

No calibrated equipment curves, distributed pipes, transport delay, hydraulic inertia,
valves, static lift, cavitation/NPSH, minimum compressor speed, ramping, hysteresis,
compressor cycling, part-load efficiency, condenser/environmental coupling, COP,
electrical consumption, pump heat, sensor dynamics, faults or multiphase water model
exists. The constant-property model is not validated across extreme temperatures or
loads; finite numbers do not imply a credible operating regime. Very low speed still
uses the ideal curves, whose real-world affinity applicability is limited.

Phase 2 implements PID, startup/shutdown sequencing, alarms, permissives, interlocks
and modes outside this physical package; see CONTROLS.md. These controls generate the
same independent physical inputs and do not alter the equations or numerical limits.
Differential-pressure control is not implemented. Protocols, telemetry services, twins
and AI remain later roadmap work.

## Phase 7 effective model parameters

A run may derive the pump shutoff head, loop resistance or chiller rated capacity from
baseline configuration, and may add external heat load. `ChilledWaterPlant.operating_point`
provides the same quadratic calculation to the controller and physical step. Clearing
restores baseline configuration while carrying forward both thermal inventories.
