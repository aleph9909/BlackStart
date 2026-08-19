# Safety Model

## Phase 0 status

There is no AI agent, protocol write path, operator UI, or autonomous actuation service in Phase 0. Therefore no claim is made that an executable safety policy engine exists.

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
