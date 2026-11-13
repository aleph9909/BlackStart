"""Versioned deterministic eligibility rules for the simulated plant."""

import math
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Literal

from packages.operations.models import Action, Mode, Proposal, digest


@dataclass(frozen=True)
class Limits:
    version: str = "phase10-v1"
    minimum_c: float = 6.5
    maximum_c: float = 9.0
    maximum_step_c: float = 0.5
    minimum_wall_s: float = 60
    minimum_scans: int = 60
    rolling_wall_s: float = 600
    rolling_movement_c: float = 1.0
    session_actions: int = 4
    max_sample_age_s: float = 2
    stable_scans: int = 20
    stable_error_c: float = 0.25
    stable_span_c: float = 0.1
    proposal_wall_s: float = 300
    approval_wall_s: float = 60
    verification_wall_s: float = 60
    sequence_scans: int = 40
    setpoint_scans: int = 650
    settled_error_c: float = 0.15
    settled_scans: int = 5

    @property
    def digest(self) -> str:
        allowlist = {action.value: tier(action) for action in Action}
        return digest({"limits": asdict(self), "allowlist": allowlist})


@dataclass(frozen=True)
class State:
    """Policy projection from one owner-completed scan and the live pending request."""

    instance: str
    scan: int
    simulation_s: float
    sampled_monotonic: float
    request_revision: int
    context_epoch: int
    mode: str
    pending_mode: str
    run: bool
    pending_run: bool
    pending_reset: bool
    pump: str
    chiller: str
    applied_c: float
    pending_c: float
    supply_c: float
    flow_kg_s: float
    pump_command: float
    chiller_command: float
    pump_owner: str
    chiller_owner: str
    pump_permissive: bool
    flow_permissive: bool
    no_hard_trip: bool
    flow_interlock: bool
    pump_interlock: bool
    temperature_alarm: bool
    safety_alarm: bool
    stable: bool

    @property
    def context(self) -> tuple[object, ...]:
        return (
            self.request_revision,
            self.mode,
            self.pending_mode,
            self.run,
            self.pending_run,
            self.pending_reset,
            self.pump,
            self.chiller,
            self.applied_c,
            self.pending_c,
            self.pump_owner,
            self.chiller_owner,
            self.pump_permissive,
            self.flow_permissive,
            self.no_hard_trip,
            self.flow_interlock,
            self.pump_interlock,
            self.temperature_alarm,
            self.safety_alarm,
        )

    @property
    def fingerprint(self) -> str:
        return digest((self.instance, self.context_epoch, self.context))


@dataclass(frozen=True)
class Adjustment:
    monotonic: float
    scan: int
    magnitude_c: float


@dataclass(frozen=True)
class Decision:
    result: Literal["DENIED", "ELIGIBLE_AUTO", "REQUIRES_APPROVAL"]
    tier: int
    reason: str


def tier(action: Action) -> int:
    return 1 if action == Action.SET_CHWS_SETPOINT else 2


def evaluate(
    proposal: Proposal,
    state: State | None,
    limits: Limits,
    mode: Mode,
    *,
    now_utc: datetime,
    monotonic: float,
    deadline: float,
    expected_context: str,
    pending: bool,
    adjustments: tuple[Adjustment, ...],
) -> Decision:
    action = proposal.submission.recommendation.action
    risk = tier(action)
    if reason := _preflight(
        proposal, state, limits, mode, now_utc, monotonic, deadline, expected_context, pending
    ):
        return Decision("DENIED", risk, reason)
    assert state is not None
    if action == Action.SET_CHWS_SETPOINT:
        value = proposal.submission.recommendation.value
        assert type(value) is float
        reason = _setpoint(value, state, limits, mode, monotonic, adjustments)
        return (
            Decision("DENIED", risk, reason)
            if reason
            else Decision("ELIGIBLE_AUTO", risk, "BOUNDED_SETPOINT")
        )
    if mode not in (Mode.APPROVAL_ONLY, Mode.BOUNDED_AUTO):
        return Decision("DENIED", risk, "APPROVAL_EXECUTION_DISABLED")
    if action == Action.START_PLANT and not state.run and state.pump == state.chiller == "OFF":
        return Decision("REQUIRES_APPROVAL", risk, "START_FROM_OFF")
    if (
        action == Action.STOP_PLANT
        and state.run
        and state.pump == state.chiller == "RUNNING"
        and state.pump_permissive
        and state.flow_permissive
    ):
        return Decision("REQUIRES_APPROVAL", risk, "STOP_FROM_RUNNING")
    return Decision("DENIED", risk, "EQUIPMENT_STATE")


def _preflight(
    proposal: Proposal,
    state: State | None,
    limits: Limits,
    mode: Mode,
    now_utc: datetime,
    monotonic: float,
    deadline: float,
    context: str,
    pending: bool,
) -> str | None:
    if mode is Mode.DISABLED:
        return "OPERATIONS_DISABLED"
    if (
        not proposal.created_at_utc <= now_utc < proposal.expires_at_utc
        or not math.isfinite(monotonic)
        or not math.isfinite(deadline)
        or not 0 < deadline - monotonic <= limits.proposal_wall_s
    ):
        return "PROPOSAL_EXPIRED"
    if state is None or not 0 <= monotonic - state.sampled_monotonic <= limits.max_sample_age_s:
        return "STATE_UNAVAILABLE"
    if str(proposal.plant_instance_id) != state.instance:
        return "PLANT_INSTANCE_CHANGED"
    if state.scan < 1 or not all(
        math.isfinite(value)
        for value in (state.simulation_s, state.supply_c, state.applied_c, state.pending_c)
    ):
        return "STATE_UNAVAILABLE"
    if state.flow_interlock or state.pump_interlock or state.safety_alarm or not state.no_hard_trip:
        return "HARD_SAFETY"
    if state.pump == "FAULTED" or state.chiller == "FAULTED":
        return "HARD_SAFETY"
    if state.fingerprint != context:
        return "OPERATING_CONTEXT_CHANGED"
    if pending:
        return "EXECUTION_PENDING_OR_UNKNOWN"
    if state.mode != "AUTO" or state.pending_mode != "AUTO":
        return "AUTO_REQUIRED"
    if state.run != state.pending_run or state.pending_reset or state.applied_c != state.pending_c:
        return "OPERATOR_REQUEST_PENDING"
    return None


def _setpoint(
    value: float,
    state: State,
    limits: Limits,
    mode: Mode,
    now: float,
    adjustments: tuple[Adjustment, ...],
) -> str | None:
    change = abs(value - state.applied_c)
    if not limits.minimum_c <= value <= limits.maximum_c:
        return "SETPOINT_ENVELOPE"
    if not 0 < change <= limits.maximum_step_c:
        return "SETPOINT_STEP"
    if mode is not Mode.BOUNDED_AUTO:
        return "AUTOMATIC_AUTHORITY_DISABLED"
    if (
        not state.run
        or state.pump != "RUNNING"
        or state.chiller != "RUNNING"
        or not state.pump_permissive
        or not state.flow_permissive
        or not state.stable
        or state.temperature_alarm
        or state.pump_owner != "AUTO"
        or state.chiller_owner != "AUTO"
    ):
        return "UNSTABLE_OR_UNAVAILABLE"
    if len(adjustments) >= limits.session_actions:
        return "SESSION_LIMIT"
    if any(
        not math.isfinite(item.monotonic)
        or not math.isfinite(item.magnitude_c)
        or now - item.monotonic < limits.minimum_wall_s
        or state.scan - item.scan < limits.minimum_scans
        for item in adjustments
    ):
        return "DUAL_CLOCK_LIMIT"
    movement = sum(
        item.magnitude_c for item in adjustments if now - item.monotonic < limits.rolling_wall_s
    )
    return "ROLLING_MOVEMENT_LIMIT" if movement + change > limits.rolling_movement_c else None
