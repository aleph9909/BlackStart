# ADR-0011 · Policy-governed simulated operations

## Status

Accepted in Phase 10, merged in PR #11. Phase 11 displays an exported copy of the
audit ledger while the local owner retains this authorization boundary.

## Decision

Keep the investigator read-only. A separate recommendation-only provider session
outputs a typed proposal export based on an identified Phase 9 investigation.
The local owner validates the evidence links and acquisition run. Deterministic
policy evaluates the completed scan independently. Bounded setpoints may receive
automatic authorization after local enablement. START and STOP require a short-lived
approval bound to the exact proposal and current safety context.

Reuse the existing synchronous Phase 3 request bridge from the owner event loop
and compare the pending request revision before submitting. Use the existing
Phase 2 scan and its outputs for separate application and process verification.
Expose read-only industrial listeners in the Phase 10 service. Authentication is
a private operator UID over a Unix socket. Maintain a separate SQLite ledger with
atomic approval consumption and attempt reservation.

## Consequences

The controller retains physical authority. The shared Phase 3 bridge preserves
the legacy default and offers request revision checks to the local owner. A remote
gateway would introduce a state/submission race and more ambiguous recovery.
Keeping the ledger on the owner host enables durability without using telemetry
storage as a command system. A restart can leave ambiguity across the database and
request boundary, so further execution requires reconciliation and past intents
are never automatically replayed.

RESET and MANUAL requests are excluded. The trip latch and independent STOP/reset/
START recovery rules remain Phase 2 behavior. The operating mode, safety envelope,
operator identity limits and acceptance commands are documented in
[CONSTRAINED_AI_OPERATIONS.md](../CONSTRAINED_AI_OPERATIONS.md).
