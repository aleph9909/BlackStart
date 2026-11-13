# Phase 2 industrial controls

## Scope and runtime

`python -m services.simulator --scenario controls` runs the complete 1230 s acceptance
scenario by default. `--steps` and `--duration-s` can explicitly shorten or extend it.
Explicit `--heat-load-kw`, `--pump-command` and `--chiller-command` are rejected with
`--scenario controls`, because this scenario owns its scripted load/control inputs.
The constant, acceptance, and proportional demonstrations retain the Phase 1 runner.
No protocols, external runtime dependencies, frontend, or fault framework are added.

`run_controlled_simulation` composes the immutable control state, physical plant and
injected clock. `PlantController.step` is the sole producer of final physical commands.
It selects mode ownership, sequences equipment, evaluates safety and produces
`PlantInputs`. The existing `ChilledWaterPlant.step(state, inputs, dt_s)` remains unchanged.

## PID equation and tuning

The cooling loop uses SI temperature, a 280.15 K (7 °C) requested setpoint, and
`ControlDirection.PV_MINUS_SP`. Increasing output increases requested cooling.
The reusable PID also supports `SP_MINUS_PV` for a process with the opposite direction.
With direction `s` equal to +1 for cooling or -1 for the opposite convention:

```text
e = s * (PV - SP)
P = Kp * e
Delta_I = Ki * e * dt
D = s * Kd * (PV - PV_previous) / dt   [zero for first sample]
I_candidate = I_previous + Delta_I
u_candidate = bias + P + I_candidate + D
```

Conditional integration rejects `Delta_I` only when it pushes `u_candidate` farther
above the maximum or below the minimum. An increment that unwinds an existing saturated
integrator is allowed. The accepted integral gives `u_raw = bias + P + I + D` and
`u = clamp(u_raw, min, max)`. Output is a fraction of rated cooling capacity, which
remains separately limited by Phase 1 physics. The anti-windup addresses command
saturation; there is no physical-capacity estimator or downstream actuator tracking.

Default illustrative tuning: Kp = 0.3 fraction/K, Ki = 0.003 fraction/(K·s), Kd = 0,
bias = 0.6, bounds = [0, 1], sample time = 1 s. Gains are learning-model tuning,
not calibrated equipment parameters. Derivative is on measurement, without filtering;
changing SP causes no derivative kick. `reset()` returns zero integral and no previous PV.
The standalone PID accepts arbitrary ordered finite bounds; the chiller adapter requires
bounds within [0, 1] and a zero minimum so safety shutdown can track zero.

During MANUAL, the PID tracks the manual command through
`I = tracked_output - bias - P - D`, instead of integrating error. The first AUTO
scan tracks the last physical command, including if the setpoint has changed; later
scans resume integration. If manual output exceeds a reduced configured AUTO maximum,
tracking clips to that AUTO maximum and transfer necessarily reduces output. MANUAL
physical output still uses its separately validated [0, 1] command. On startup the PID
resets; when sequence/safety removes authority it tracks zero. The published PID output
is therefore distinct from the final physical command and its owner.

## Equipment and supervisory sequence

P-101 and CH-01 each carry `EquipmentStatus(state, elapsed_s)`:
OFF → STARTING → RUNNING → STOPPING → OFF. The reusable machine also supports latched
FAULTED. CH-01 has an implemented hard-trip path; P-101 has no modeled trip source.
Pump faults remain future equipment/fault work. OFF never skips STARTING,
even with zero configured delay. STARTING cancellation enters STOPPING. Restart requests
during STOPPING must wait for OFF, then begin STARTING again.

| Equipment | Start delay | Stop delay | Physical action |
|---|---:|---:|---|
| P-101 | 3 s | 5 s | AUTO/MANUAL speed in normal operation; SEQUENCE holds rundown speed; zero in OFF/FAULTED |
| CH-01 | 5 s | 3 s | Capacity only in RUNNING with run intent and all hard permissives |

These are control timers, not motor acceleration or compressor thermodynamics.
Pump proof requires RUNNING control state and real algebraic flow; a RUNNING state
alone does not assert that circulation exists. Pump has no invented motor-fault input.
The reusable state machine supports a trip; the plant's implemented trip source is
loss of required pump/flow conditions for the chiller.

START requests the pump. After its startup delay and previous-interval flow proof,
the chiller may enter STARTING; after its delay, the chiller receives PID or manual
capacity authority. STOP removes capacity immediately, completes chiller STOPPING,
then enters pump STOPPING/rundown. The pump remains requested through chiller shutdown. Sequencing takes actual pump-speed
authority on STOP, holds it through chiller shutdown and pump STOPPING, and reports
`pump_owner="SEQUENCE"`. The command remains held even if a later START or mode change
arrives before STOPPING completes.
`pump_run_requested` and `chiller_run_requested` expose these derived requests; their
false values mean stop is requested. The original operator request remains visible too.

## Permissives and interlocks

| Signal | Start permissive | STARTING/RUNNING/STOPPING interlock |
|---|---|---|
| Pump control state is RUNNING | `pump_running` | `pump_unavailable` if lost |
| Previous interval flow and this interval's resolved pump flow ≥ 5 kg/s | `minimum_flow` | `loss_of_flow` if lost |
| No latched chiller fault and no current hard trip | `no_hard_trip` | Fault latch removes authority until reset |

`all_satisfied` is derived from individually exposed permissives. The flow resolver is
injected by orchestration and calls the existing Phase 1 pump operating-point method;
it neither duplicates the hydraulic equation nor guesses a sensor value. Requiring the
resolved current command's flow closes the same-scan gap when MANUAL sets pump speed to
zero or below minimum while previous flow is still healthy. Previous interval proof
prevents the chiller starting before circulation has actually been applied.

Loss of required conditions in STARTING, RUNNING or STOPPING immediately latches CH-01 FAULTED
and emits zero capacity in that interval. Hard trips outrank reset, mode, PID, operator
intent and sequencing. A latched fault rejects START even if flow returns. STOP with
`reset=True` clears the chiller fault; a subsequent START restarts the sequence.
There is no automatic restart and no bypass flag.

The invariant in code, tests, safety documentation and ADR is:
**No control path energizes the chiller unless all required hard permissives are satisfied.**
**MANUAL changes normal ownership but never bypasses hard interlocks.**

## Ownership

AUTO selects configured pump speed (0.8 by default, 16 kg/s) and the CHWS PID.
MANUAL selects separate typed operator pump/chiller fractions. The sequence gates
operating states and safety gates final chiller capacity. `pump_owner` and
`chiller_owner` expose AUTO, MANUAL, SEQUENCE or INTERLOCK. A stopped plant cannot be
energized merely by a nonzero manual capacity request. There is no pump-pressure PID,
remote pressure sensor, multi-equipment staging or external actuation path.

### Shutdown command retention and fallback

`PlantControlState.last_pump_command` records the final applied command each scan.
When sequencing owns rundown, it resolves that stored command through the existing pump
model. If resolved flow meets `minimum_flow_kg_s` (5 kg/s by default), the same command
is held. Otherwise it selects configured `auto_pump` (0.8 by default) as the shutdown
fallback. The controlled runner validates the timestep at this fallback speed even
for entirely MANUAL schedules, before advancing control or clock.

The fallback is still subject to current flow resolution and previous-interval proof;
it never fabricates circulation. If either proof fails while CH-01 is STARTING, RUNNING
or STOPPING, or the pump is unavailable, hard trip behavior still applies. A fallback
configuration that cannot supply required flow cannot establish a permissive. A normal
STOP carrying `manual_pump=0` therefore retains safe circulation; genuinely unavailable
circulation still trips. Once chiller shutdown and pump rundown finish, the final
pump command is zero. Normal operating MANUAL speed loss with `run=True` still trips.

## Alarm semantics

| Identity | Condition / threshold | Hysteresis | Delay / clear |
|---|---|---:|---|
| CHWS_HIGH | Supply > 12 °C | Holds until supply ≤ 11.5 °C | 5 s qualification; immediate clear |
| CHWS_LOW | Supply < 5 °C | Holds until supply ≥ 5.5 °C | 5 s qualification; immediate clear |
| LOSS_OF_FLOW | Required operating flow lost | Uses 5 kg/s proof | Immediate; persists during trip until proof returns or reset |
| CHILLER_TRIPPED | Chiller FAULTED latch | State-based | Immediate; clears with accepted reset |

Temperature alarms are enabled when run is requested or the chiller is faulted;
normal STOP suppresses them. Their hysteresis applies to the condition even during
qualification. Each alarm exposes identity, condition, active and pending time.
A condition is the evaluated predicate, an alarm is its annunciated state, and an
interlock is independent immediate safety authority. Temperature alarms are advisory:
they do not trip equipment. A flow trip never waits for alarm debounce. No acknowledgement,
shelving, historian or ISA-18.2 workflow exists.

## Sampling and observability

Controls execute once at each simulation interval start. PID sample time and injected
clock step must exactly equal simulation dt. There is no wall-clock time, asynchronous
scheduler or hidden substep. A slower independent control scheduler is deferred.

1. Read physical temperatures at interval start, prior interval flow and control memory.
2. Select the interval equipment states/normal commands; resolve current pump flow.
3. Apply permissives/interlocks, update PID and alarm state, emit final physical inputs.
4. Hold inputs through physics `[start_time_s, end_time_s)`.
5. Observe the resulting physical state at interval end and retain its flow for next scan.

An equipment state's elapsed time in the output includes the held duration credited
for this interval; the next scan checks it to decide a delayed transition. Transitions
occur at scan boundaries, rounded up to the next sample. Alarm qualification similarly
credits dt for each scan whose condition is true; reaching delay activates that scan's
alarm. This is a sampled qualification convention, not continuous sensor observation.
Schedules use elapsed time relative to the injected clock origin; off-grid changes apply
at the first subsequent interval start.

`ControlledSample` groups the original timestamped `SimulationSample` and
`PlantControlOutput`; no control fields enter physical `PlantState`. Outputs expose
operator intent/mode, derived requests, equipment states/timers, individual permissives,
interlocks, alarm states, command owners, final inputs and PID SP/PV/error/P/I/D/raw/output/
saturation/tracking. The CLI reports interval-end physical temperatures and interval-start
PID PV separately, and prints state/alarm/load/mode changes between periodic rows.

## Acceptance evidence (default 1 s samples)

| Interval start / event (s) | Result |
|---|---|
| 0 | OFF, both commands zero |
| 10 | Pump STARTING |
| 13 | Pump RUNNING; flow proven; chiller STARTING |
| 18 | Chiller RUNNING; AUTO PID owns capacity |
| 400 | 300→400 kW load step; preceding CHWS ≈ 6.978 °C |
| 800 | Prior CHWS ≈ 7.007 °C; MANUAL pump = 0 trips chiller in this very interval |
| 810 | STOP/reset; fault clears, pump rundown restores circulation |
| 820 / 828 | Pump restart / chiller RUNNING |
| 1200 | Prior CHWS ≈ 6.985 °C; STOP removes capacity immediately |
| 1203 / 1204 / 1209 | Chiller OFF / pump STOPPING / plant OFF |
| 1230 | Simulation ends OFF |

CLI rows use interval end: the event at 800 s appears in the row ending at 801 s.
Longer stabilization periods are intentional: the modeled inventories retain heat.
The flow outage is a real operator pump command, not a fabricated equipment/sensor failure.
The external load continues after STOP and therefore warms the return inventory.

## Verification and limitations

PID tests first exercise the existing plant with independently fixed pump speed:
setpoint response, 300→400 kW disturbance/recovery, overload saturation, physical cooling
limits, anti-windup, deterministic replay and 0.25/0.5/1/2 s sample periods. Unit tests
also cover P/I/D, reset, bounds, direction, tracking, numerical/configuration validation,
equipment transitions/timers, permissives, MANUAL safety, reset latch and alarms. Integration
checks cover the complete sequence, sample timing, mode transfer and CLI. Dedicated
shutdown regressions cover atomic STOP plus zero MANUAL pump request,
nonzero MANUAL and AUTO STOP, held command ownership throughout rundown, unsafe retained
command fallback, actual flow/pump-proof loss during STOPPING and restart/mode changes.
A physical-model MANUAL shutdown demonstration and CLI input-conflict cases are tested.
All 186 Phase 1 checks remain in place; Phase 1 physics source and domain models are unchanged.

Equipment coefficients, tuning and delays are illustrative. Pump proof comes from the
simulated algebraic flow, not a sensor or motor contact. There are no OEM lockouts,
minimum compressor run/off times, derivative filtering, sensor quality, communication
failures, alarm acknowledgement, variable pressure control, injected hard faults or
fault laboratory. Unrealistic loads/setpoints remain outside model calibration.
Protocol and later-phase work remain deferred.

## Phase 3 external request source

The separate industrial protocol service supplies the same `PlantControlRequest` to the
unchanged Phase 2 controller. Protocol writes are pending intent, not final actuator
commands; stored MANUAL values in AUTO cannot steal authority. Reset is consumed as a
one-scan pulse, with the existing STOP/reset/START requirements unchanged. Applied PID
setpoint/mode, output, final commands, observations and owners remain separately visible.
Source timing remains the scan start; resulting physical temperatures are at interval
end. The original controlled runner and all equations, gates and demonstrations above
are unchanged. See PROTOCOLS.md and ADR-0004 for the new boundary.

## Phase 7 controlled failure scenarios

Faulted pump or loop performance reaches current-scan proof before the controller issues
its command. Previous measured/model flow proof remains in effect. Reporting faults
are applied after control and physics. Operator scenarios use the same pending-request
validation and one-scan reset consumption as other industrial requests.

## Phase 10 supervisory intake

The local operations owner submits a bounded setpoint or an explicitly approved
RUN request. The next controlled scan independently resolves sequencing, PID
authority and interlocks. Command verification uses the resulting control and
physical samples. See [Phase 10](CONSTRAINED_AI_OPERATIONS.md).
