# Safety Model

## Phase 2 executable equipment authority

`PlantController.step` is the single final command path for controlled simulation.
No control path may energize CH-01 unless its hard permissives are all satisfied:
pump RUNNING, minimum proven flow, and no hard trip. Previous physical flow and the
resolved current pump-command flow must both meet 5 kg/s by default. This removes
capacity immediately during run intent when MANUAL reduces speed below minimum, even if prior flow is healthy.

Loss of pump/flow during chiller STARTING, RUNNING or STOPPING overrides AUTO, MANUAL, PID,
sequencing and operator requests; chiller capacity is zero in that same interval and
FAULTED latches. STOP/reset and subsequent START are required. MANUAL changes normal
command ownership and never bypasses hard interlocks. Startup/shutdown gates apply
in both modes. CHWS advisory alarms cannot grant or revoke safety authority.

During orderly STOP, sequencing temporarily owns the physical pump circulation command
through chiller shutdown and pump rundown. It holds the last applied pump command only
if the existing pump model resolves minimum required flow; otherwise it selects the
configured AUTO command as fallback. `pump_owner="SEQUENCE"` corresponds to this held
command, not the current MANUAL request. An atomic STOP plus `manual_pump=0` cannot
remove rundown flow. Actual loss of previous/current flow proof or pump availability
still trips CH-01 during STOPPING; shutdown is never an interlock bypass.

These invariants are implemented, tested and recorded in ADR-0003. Physical heat-transfer
limits remain independent equipment equations. There is no AI, protocol write path,
operator UI, real PLC policy engine or external actuation service. See CONTROLS.md for
exact proof, timing, reset and alarm semantics.

## Architectural invariants

1. AI reasoning is never equivalent to command authority.
2. Commands must eventually pass deterministic policy checks outside the LLM.
3. Safety limits must be enforced outside the LLM.
4. Communications failure must not imply healthy equipment.
5. Missing telemetry must be represented as unknown/stale rather than guessed.
6. Operator overrides must be observable.
7. Manual and automatic authority must remain distinguishable.
8. Counterfactual simulation must never mutate live plant state.
9. Historical telemetry must not be rewritten to agree with a diagnosis.
10. Fault injection must remain distinguishable from naturally simulated conditions.
11. A successful network write is not proof of physical completion.
12. Commanded state and observed state must remain distinct.
13. An AI agent must never be able to modify the policy that defines its own authority.

## Planned authority levels

Future phases may implement observe, diagnose, recommend, bounded deterministic actuation, and human-approved actuation. Disabling safety interlocks, bypassing hard limits, and modifying the authority policy itself must remain forbidden to an AI agent. These levels are documentation only until implemented and tested.
