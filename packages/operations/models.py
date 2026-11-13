"""Immutable Phase 10 contracts. This module holds no command authority."""

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

type EvidenceID = Annotated[str, StringConstraints(pattern=r"^E[1-9][0-9]{0,3}$")]
type Explanation = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=800)
]


class Action(StrEnum):
    SET_CHWS_SETPOINT = "SET_CHWS_SETPOINT"
    START_PLANT = "START_PLANT"
    STOP_PLANT = "STOP_PLANT"


class Mode(StrEnum):
    DISABLED = "DISABLED"
    PROPOSAL_ONLY = "PROPOSAL_ONLY"
    APPROVAL_ONLY = "APPROVAL_ONLY"
    BOUNDED_AUTO = "BOUNDED_AUTO"


class Status(StrEnum):
    PROPOSED = "PROPOSED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPROVED = "APPROVED"
    DENIED = "DENIED"
    EXPIRED = "EXPIRED"
    EXECUTING = "EXECUTING"
    SUBMITTED = "SUBMITTED"
    OBSERVED_APPLIED = "OBSERVED_APPLIED"
    NOT_APPLIED = "NOT_APPLIED"
    NOT_ACHIEVED = "NOT_ACHIEVED"
    UNKNOWN = "UNKNOWN"


PENDING = (Status.EXECUTING, Status.SUBMITTED)
OPEN = (Status.PROPOSED, Status.AWAITING_APPROVAL, Status.APPROVED)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class Recommendation(Contract):
    action: Action
    target: Literal["control.chws.setpoint", "request.run"]
    value: float | bool
    unit: Literal["°C", "1"]
    explanation: Explanation
    evidence_ids: Annotated[tuple[EvidenceID, ...], Field(min_length=1, max_length=12)]

    @model_validator(mode="after")
    def validate_action(self) -> "Recommendation":
        if self.action == Action.SET_CHWS_SETPOINT:
            if (
                self.target != "control.chws.setpoint"
                or self.unit != "°C"
                or type(self.value) is not float
                or not 4.0 <= self.value <= 20.0
            ):
                raise ValueError("setpoint requires a Celsius number in the Phase 3 request range")
        elif (
            self.target != "request.run"
            or self.unit != "1"
            or self.value is not (self.action == Action.START_PLANT)
        ):
            raise ValueError("run request does not match the selected action")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence citations must be unique")
        return self


class RecommendationResult(Contract):
    recommendation: Recommendation | None


class Submission(Contract):
    """Proposal-only export. The trusted owner reopens the investigation by ID."""

    investigation_id: UUID
    source_model: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    recommendation: Recommendation


class Proposal(Contract):
    schema_version: Literal[1] = 1
    proposal_id: UUID
    submission: Submission
    investigation_digest: str
    source_run_id: UUID | None
    plant_instance_id: UUID
    created_at_utc: datetime
    expires_at_utc: datetime

    @property
    def digest(self) -> str:
        return digest(self.model_dump(mode="json"))


def encode(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: object) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()
