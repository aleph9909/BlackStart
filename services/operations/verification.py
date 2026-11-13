"""Interpret observed controller application separately from the process outcome."""

import math
from dataclasses import dataclass, field

from packages.operations.models import Action, Recommendation, Status
from packages.operations.policy import Limits, State


@dataclass
class Verification:
    action_id: str
    recommendation: Recommendation
    accepted_revision: int
    accepted_scan: int
    accepted_monotonic: float
    initial: State
    limits: Limits
    applied: bool = False
    last_observed_scan: int | None = None
    sequence: set[str] = field(default_factory=set)
    settled: int = 0

    def inspect(self, state: State | None, now: float) -> tuple[Status | None, str]:
        if state is None or state.instance != self.initial.instance:
            return Status.UNKNOWN, "AUTHORITATIVE_SCAN_UNAVAILABLE"
        if now - self.accepted_monotonic >= self.limits.verification_wall_s:
            return Status.UNKNOWN, "VERIFICATION_WALL_TIMEOUT"
        if state.scan <= self.accepted_scan:
            return None, "AWAITING_SCAN"
        previous = (
            self.accepted_scan if self.last_observed_scan is None else self.last_observed_scan
        )
        if state.scan != previous + 1:
            return Status.UNKNOWN, "VERIFICATION_SCAN_GAP"
        self.last_observed_scan = state.scan
        if state.request_revision != self.accepted_revision:
            return Status.UNKNOWN, "OPERATOR_SUPERSEDED_REQUEST"

        action = self.recommendation.action
        matches = (
            math.isclose(
                state.applied_c, float(self.recommendation.value), rel_tol=0, abs_tol=1e-10
            )
            if action == Action.SET_CHWS_SETPOINT
            else state.run is self.recommendation.value
        )
        self.applied |= matches and state.mode == "AUTO"
        if state.flow_interlock or state.pump_interlock or state.chiller == "FAULTED":
            return (
                Status.NOT_ACHIEVED if self.applied else Status.NOT_APPLIED,
                "PHASE_2_HARD_SAFETY",
            )
        achieved = False
        deadline = self.limits.sequence_scans
        if self.applied:
            match action:
                case Action.SET_CHWS_SETPOINT:
                    deadline = self.limits.setpoint_scans
                    if (
                        state.chiller == state.pump == "RUNNING"
                        and state.flow_permissive
                        and abs(state.supply_c - state.applied_c) <= self.limits.settled_error_c
                        and (state.supply_c - self.initial.supply_c)
                        * (state.applied_c - self.initial.applied_c)
                        > 0
                    ):
                        self.settled += 1
                    else:
                        self.settled = 0
                    achieved = self.settled >= self.limits.settled_scans
                case Action.START_PLANT:
                    if state.pump == "STARTING":
                        self.sequence.add("PUMP_STARTING")
                    if (
                        "PUMP_STARTING" in self.sequence
                        and state.chiller == "STARTING"
                        and state.pump == "RUNNING"
                        and state.flow_permissive
                        and state.chiller_command == 0
                    ):
                        self.sequence.add("PROVEN_CHILLER_START")
                    achieved = (
                        "PROVEN_CHILLER_START" in self.sequence
                        and state.pump == state.chiller == "RUNNING"
                        and state.flow_permissive
                        and state.pump_permissive
                        and state.no_hard_trip
                    )
                case Action.STOP_PLANT:
                    if (
                        state.chiller == "STOPPING"
                        and state.pump == "RUNNING"
                        and state.chiller_command == 0
                        and state.flow_permissive
                    ):
                        self.sequence.add("CHILLER_RUNDOWN_CIRCULATION")
                    if (
                        "CHILLER_RUNDOWN_CIRCULATION" in self.sequence
                        and state.pump == "STOPPING"
                        and state.chiller == "OFF"
                        and state.pump_command > 0
                    ):
                        self.sequence.add("PUMP_RUNDOWN")
                    achieved = (
                        "PUMP_RUNDOWN" in self.sequence
                        and state.chiller == state.pump == "OFF"
                        and state.pump_command == state.chiller_command == state.flow_kg_s == 0
                    )
        if achieved:
            return Status.OBSERVED_APPLIED, "PHYSICAL_OUTCOME_OBSERVED"
        if state.scan - self.accepted_scan >= deadline:
            return (
                Status.NOT_ACHIEVED if self.applied else Status.NOT_APPLIED,
                "VERIFICATION_SCAN_DEADLINE",
            )
        return None, "VERIFYING"
