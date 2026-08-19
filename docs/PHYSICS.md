# Phase 0 Physics

## Purpose

Phase 0 uses the smallest equation-based chilled-water model that can demonstrate deterministic process evolution, thermal directionality, control action, and an energy-balance invariant. It is a learning model, not a design or commissioning model.

## Internal units

Temperature is °C (temperature differences are numerically equivalent to K), mass flow kg/s, water mass kg, specific heat kJ/(kg·K), thermal power kW = kJ/s, and time s. No hidden unit conversions exist.

## State

The loop is represented by two perfectly mixed water nodes: supply temperature `T_s` and return temperature `T_r`, with configured water masses `M_s` and `M_r`.

## Pump relationship

For shared normalized command `u` in `[0, 1]`:

```text
m_dot = u * m_dot_rated
```

This is intentionally simpler than a real pump curve or VFD/system-curve interaction.

## Chiller relationship

```text
Q_cooling = u * Q_cooling_rated
```

A single command driving both pump and chiller is a Phase 0 simplification. Independent equipment behavior belongs in Phase 1.

## Convective transport

```text
Q_transport = m_dot * c_p * (T_r - T_s)
```

where `c_p = 4.186 kJ/(kg·K)` by default. If `T_r > T_s`, `Q_transport` is positive.

## Return-node energy balance

```text
M_r * c_p * dT_r/dt = Q_load - Q_transport

dT_r/dt = (Q_load - Q_transport) / (M_r * c_p)
```

Holding other conditions fixed, increasing `Q_load` increases the return-temperature rate of change.

## Supply-node energy balance

```text
M_s * c_p * dT_s/dt = Q_transport - Q_cooling

dT_s/dt = (Q_transport - Q_cooling) / (M_s * c_p)
```

For the nominal Phase 0 operating region, increasing the shared cooling command drives supply temperature downward more strongly.

## Whole-loop conservation relationship

Adding the balances cancels internal transport:

```text
dE_stored/dt = Q_load - Q_cooling
```

Unit tests verify this relationship for one integration step. No ambient loss, pipe loss, pump heat, or other external energy term is modeled.

## Numerical integration

Explicit Euler is used:

```text
T_next = T_current + (dT/dt) * dt
```

Default timestep is `1.0 s`. The repository does not claim unconditional stability for arbitrary timesteps or parameters.

## Default engineering assumptions

| Quantity | Default | Meaning |
|---|---:|---|
| Water specific heat | 4.186 kJ/(kg·K) | Constant water heat-capacity approximation |
| Rated mass flow | 20 kg/s | Aggregate flow at command 1.0 |
| Rated cooling power | 500 kW | Aggregate heat removal at command 1.0 |
| Supply thermal mass | 500 kg | Lumped supply-side water inventory |
| Return thermal mass | 500 kg | Lumped return-side water inventory |
| Heat load | 300 kW | Default CLI process load |
| Supply target | 7 °C | Controller target |
| Initial supply | 9 °C | Starts above target so control action is visible |
| Initial return | 13 °C | Warm return-side initial condition |
| Default timestep | 1 s | Fixed deterministic integration step |

At the nominal 300 kW load, an equilibrium shared command near `0.6` gives about `12 kg/s` flow and `300 kW` cooling.

## Known limitations

The model omits pressure/differential pressure, pump head/system curves, pump efficiency, separate pump/chiller commands, minimum chiller flow and freeze protection, chiller COP/part-load efficiency, piping transport delay, valves, ambient/wet-bulb conditions, cooling towers, environmental heat loss, sensor dynamics/quality, and fluid-property variation.

The next physical-model iteration should address independent pump hydraulics and chiller thermal capacity before industrial protocols are added.
