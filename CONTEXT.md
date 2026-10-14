# CONTEXT.md

## Current phase

**Phase 2 — Industrial controls is implemented.** Future capabilities belong in ROADMAP.md.
BlackStart is a local deterministic, dependency-free Python 3.12+ chilled-water learning
model. Phase 1 physics remains unchanged; Phase 2 adds sampled PID, equipment sequencing,
modes, permissives, hard interlocks and a small alarm engine outside physics.

## Authoritative runtime

`python -m services.simulator --scenario controls` calls
`services.simulator.controlled.run_controlled_simulation`; its default complete run is
1230 s at 1 s steps. The controlled runner injects the existing pump operating-point
resolver into `PlantController`, passes explicit immutable control/physical state,
receives final `PlantInputs`, calls `ChilledWaterPlant.step`, advances the injected clock
and emits `ControlledSample(physical, control)`.

The constant, Phase 1 acceptance and optional proportional demonstrations retain
`run_simulation` and their original interfaces. Physics imports no controls and never
reads wall-clock time. There is no network or external infrastructure.

## Physical truth and units

Independent `PumpCommand` and `ChillerCommand` carry fractions in [0, 1]. `PlantInputs`
adds a nonnegative external load in W. `PlantState` contains only instantaneous
supply/return K. `StepResult` exposes before state, interval inputs/equipment observations
and after state; `SimulationSample` explicitly timestamps `[start_time_s, end_time_s)`.

The closed loop has a quadratic centrifugal pump and separately configured hydraulic
resistance, an ideal flow/temperature-limited evaporator, and two conservative well-mixed
water inventories. Pump/system configuration ownership is unchanged. At full speed:
20 kg/s, 20 m head. Chiller rated capacity: 500 kW; maximum evaporator drop: 8 K;
minimum active-cooling leaving envelope: 4 °C. Already-colder inlet water passes without
invented heating. This envelope is not a global validity bound or a control trip.

Euler requires `dt <= 1/[m_dot*(1/M_s + 1/M_r)]` at nonzero flow (12.5 s at full
speed with default inventories). Physics neither clamps telemetry nor changes its
energy equation `Delta_E = (Q_load - Q_cooling)*dt`. See docs/PHYSICS.md.

## Control truth

`packages/control/pid.py` implements explicit directional P/I/D with derivative on
measurement, configured sample time, bounds, reset, conditional-integration anti-windup
and external output tracking. CHWS error is PV−SP; positive error requests more cooling.
Default Kp=0.3, Ki=0.003, Kd=0, bias=0.6, bounds=[0,1], SP=280.15 K.
AUTO pump speed is fixed at 0.8; no pressure network or pump PID is invented.

The reusable equipment machine supports OFF, STARTING, RUNNING, STOPPING and FAULTED.
CH-01 has an implemented trip path; P-101 has no modeled trip source. Pump faults are
deferred to future equipment/fault work.
Pump start/stop timers are 3/5 s; chiller timers are 5/3 s. START starts pump, proves
running/flow, starts chiller and grants PID/manual authority. STOP immediately removes
capacity, then completes chiller shutdown before pump rundown. Trips latch the chiller
FAULTED and require STOP/reset followed by START.

`PlantController.step` is the single final physical command owner. AUTO chooses configured
pump/PID commands; MANUAL chooses typed operator commands. Both pass the same sequence
and hard safety gate. Chiller permissives individually expose pump RUNNING, flow proof
and no hard trip. Flow proof checks both preceding physical flow and the existing
algebraic pump model at the selected current command. Flow loss or pump unavailable
during chiller STARTING/RUNNING/STOPPING trips immediately, including same-scan manual speed loss.
MANUAL never bypasses hard interlocks. No external hard-fault input or fault framework exists.

During orderly STOP, sequencing owns the actual pump speed through chiller shutdown
and pump rundown, even when the same MANUAL request sets pump speed to zero. Control
state retains the last applied pump command; the existing pump resolver must establish
minimum flow before holding it. Otherwise the configured AUTO command is used as fallback,
subject to the same hard flow proof. `pump_owner="SEQUENCE"` reports this real ownership.
Genuine flow loss during STOPPING still trips. The runner prevalidates the fallback's
numerical timestep bound, including for all-MANUAL schedules. Controls CLI scenarios
reject explicit fixed-input load/pump/chiller flags rather than ignoring them.

CHWS_HIGH (>12 °C) and CHWS_LOW (<5 °C) have 0.5 K hysteresis and 5 s qualification;
they are advisory. LOSS_OF_FLOW and CHILLER_TRIPPED announce immediate safety conditions.
No acknowledgement workflow exists. Control snapshots expose operator/derived requests,
mode, equipment states/timers, individual permissives, interlocks, alarm condition/active/
pending time, owners, final physical inputs and PID terms/raw/output/saturation/tracking.

## Timing and verification

Controls execute at interval start using start temperatures and previous interval flow;
final inputs are held through unchanged physics; resulting temperatures are observed at
interval end. Control sample time exactly matches simulation/clock dt. Timers and
qualification use explicit credited simulation seconds; changes are scan-quantized.
Off-grid scheduled changes apply at the next interval start, relative to run origin.
See docs/CONTROLS.md for exact timer/qualification and mode-transfer conventions.

The complete acceptance run starts at 10 s, steps load 300→400 kW at 400 s, settles
near 7 °C, trips at 800 s when MANUAL commands zero pump speed, resets at 810 s,
restarts at 820 s, recovers near 7 °C, stops at 1200 s and is OFF at 1209 s.
CLI time is interval end; an event at 800 s appears in the 801 s row.

271 tests retain all 186 Phase 1 checks and add 85 controls/PID/scenario/CLI cases.
Tests cover fixed-pump PID dynamics, overload, saturation recovery, 0.25/0.5/1/2 s samples,
state transitions, mode transfer, hard authority, alarms, reset, determinism and timing.
Shutdown regressions prove held pump authority, atomic MANUAL zero-command STOP,
AUTO/nonzero-MANUAL STOP, fallback validation and actual circulation loss during rundown.
Ruff, strict mypy and pytest are required quality gates.

## Known limitations and next task

Equipment curves, PID tuning and timers are illustrative. No transport delay, hydraulic
inertia, static lift, pressure network, condenser, pump heat, electrical accounting,
calibrated fluid variation, multiphase physics or real sensors exists. Control pump proof
uses model flow; no OEM lockouts, physical fault input, compressor minimum run/off time,
derivative filter, alarm acknowledgement or independent slower control scheduler exists.
Anti-windup addresses command saturation, not estimated physical capacity limitation.
Samples are retained in memory. This is not a validated design-grade model.

Phase 3 may add industrial protocols with documented tag/register access, observing and
requesting the established controller boundary rather than bypassing safety. OPC UA,
Modbus, MQTT, edge services, persistence, fault laboratory, twins, AI, hardware and UI
remain unimplemented.
