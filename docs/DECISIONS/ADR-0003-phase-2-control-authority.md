# ADR-0003 — Phase 2 deterministic control and final safety authority

## Status

Accepted for Phase 2; preserves ADR-0002's physical API and numerical boundaries.

## Context

Phase 1 accepts independent physical inputs but cannot interpret operator intent,
sequence equipment, reject a load disturbance or enforce operating permissives. Future
protocol consumers need observable control state and an unambiguous command owner.

## Decision

Keep all control behavior in `packages/control`, with a separate controlled simulator
runner. Immutable state is passed into and returned by explicit sampled functions;
physics stays independent and unchanged. Use a reusable directional PID, derivative
on measurement and conditional-integration anti-windup; see [CONTROLS.md](../CONTROLS.md)
for equations, tuning, transfer behavior and exact timing.

Use OFF/STARTING/RUNNING/STOPPING/FAULTED equipment states and simulated-second timers.
The reusable machine supports FAULTED; CH-01 has a hard-trip source, while P-101 has no
modeled trip source. Pump faults remain future equipment/fault work.
Start pump, prove flow, start chiller, then grant normal capacity authority. STOP removes
capacity immediately before completing chiller and pump shutdown. AUTO selects fixed
pump speed and PID capacity; MANUAL selects typed operator fractions, with PID tracking
and a one-scan bumpless AUTO transfer within AUTO bounds.

`PlantController.step` owns the only final command path. Its hard gate requires pump
RUNNING, minimum flow and no active hard trip. Minimum flow checks both the previous
physical interval and the resolved current pump command through the injected Phase 1
operating-point method. This avoids a same-scan gap on MANUAL speed reduction without
inventing sensors or copying hydraulic equations. Loss of pump/flow during chiller
STARTING/RUNNING/STOPPING latches FAULTED immediately; STOP/reset followed by START is required.

Orderly shutdown temporarily transfers actual pump command ownership to SEQUENCE,
through chiller shutdown and pump rundown. Store `last_pump_command` in immutable control
state and revalidate its current resolved flow before retention. If below minimum,
select configured AUTO pump speed as the fallback; retain all previous/current-flow
hard checks. A STOP request containing a zero MANUAL pump command must not create a
spurious loss-of-flow trip. Genuine lost circulation in STOPPING still latches FAULTED.
Later START/mode changes cannot steal rundown authority before STOPPING completes.
The runner prevalidates fallback-speed timestep bounds even for MANUAL-only schedules.

**No control path may energize the chiller unless all hard permissives are satisfied.**
**MANUAL ownership cannot bypass hard interlocks.** These are executable invariants,
covered in unit/integration tests and the safety model.

Keep alarm condition, debounced/hysteretic annunciation and immediate interlock authority
separate. CHWS high/low are advisory; flow loss and the chiller fault latch are observable
alarms. No alarm-management framework or Phase 7 fault injection is introduced.

Controls read temperatures/prior flow at interval start, compute final held inputs,
then physics advances `[start, end)`. PID sample time exactly equals simulation dt;
outputs explicitly separate interval-start control values from interval-end physical
state. No wall-clock execution or ambiguous implicit multi-rate scheduler exists.

## Alternatives and consequences

Embedding controls in physics would destroy controller independence. Concurrent command
writers would obscure ownership. Using MANUAL as a bypass would violate the invariant.
Checking only prior flow would permit one unsafe interval after a pump-command drop.
A remote pressure PID would invent a network sensor the model does not contain.
A full PLC/protocol, OEM compressor or fault framework would exceed Phase 2.

The result is a testable dependency-free control layer, reusable by future protocols,
with explicit immutable memory, ownership, timers and safety. Costs are illustrative
plant tuning, algebraic pump proof, scan-quantized delays, no independent control sample
scheduler, and a narrow implemented trip model. Physics capacity limits remain separate
from PID command saturation; anti-windup does not estimate unavailable physical capacity.
