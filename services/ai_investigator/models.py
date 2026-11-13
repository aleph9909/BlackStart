"""Validated inputs and evidence-linked report contract for the investigator."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from packages.edge.models import EdgeQuality, SourceProtocol

type ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=800)
]
type EvidenceID = Annotated[str, StringConstraints(pattern=r"^E[1-9][0-9]{0,3}$")]
type Citations = Annotated[list[EvidenceID], Field(min_length=1, max_length=12)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Window(StrictModel):
    start: datetime
    end: datetime
    source_run_id: UUID | None = None

    @model_validator(mode="after")
    def validate_window(self) -> "Window":
        if self.start.utcoffset() is None or self.end.utcoffset() is None:
            raise ValueError("use timezone-aware observed UTC timestamps")
        self.start, self.end = self.start.astimezone(UTC), self.end.astimezone(UTC)
        if not timedelta(0) < self.end - self.start <= timedelta(hours=24):
            raise ValueError("analysis window must be positive and at most 24 hours")
        return self


class Observation(StrictModel):
    event_id: str
    canonical_name: str
    value: float | bool | str | None
    engineering_unit: str
    classification: str
    data_type: str
    quality: EdgeQuality
    source_protocol: SourceProtocol
    source_endpoint: str
    source_run_id: str | None
    source_generation: int
    source_timestamp: datetime | None
    observed_timestamp: datetime
    ingested_at: datetime
    mqtt_marked_published_at: datetime | None
    source_clock: str
    simulation_time_s: float | None
    age_at_window_end_s: float
    freshness: Literal["recently_observed", "old_observation"]
    value_status: Literal["reported", "qualified", "unusable", "unexpected_scalar"]


type Kind = Literal[
    "observation", "canonical_definition", "document", "monitoring", "checkpoint", "simulation"
]


class Evidence(StrictModel):
    schema_version: Literal[1] = 1
    evidence_id: EvidenceID
    kind: Kind
    source: str
    time_domain: str
    retrieval_parameters: dict[str, object]
    data: dict[str, object]
    limitations: tuple[str, ...] = ()


class Claim(StrictModel):
    text: ShortText
    evidence: Citations


class Hypothesis(Claim):
    assessment: Literal[
        "supported", "plausible_unconfirmed", "contradicted", "insufficient_evidence"
    ]
    conflicting_evidence: Annotated[list[EvidenceID], Field(max_length=12)]


class CounterfactualFinding(StrictModel):
    simulated_evidence: EvidenceID
    historical_evidence: Annotated[list[EvidenceID], Field(max_length=12)]
    interpretation: ShortText
    limits: ShortText


class Report(StrictModel):
    observed_facts: Annotated[list[Claim], Field(max_length=15)]
    event_timeline: Annotated[list[Claim], Field(max_length=15)]
    hypotheses: Annotated[list[Hypothesis], Field(max_length=8)]
    counterfactual_results: Annotated[list[CounterfactualFinding], Field(max_length=3)]
    likely_explanation: Claim | None
    uncertainty: ShortText
    suggested_next_checks: Annotated[list[ShortText], Field(max_length=8)]
    limitations: Annotated[list[ShortText], Field(max_length=8)]

    def verify(self, evidence: dict[str, Evidence]) -> None:
        def references(ids: list[str], allowed: set[Kind]) -> None:
            if any(key not in evidence or evidence[key].kind not in allowed for key in ids):
                raise ValueError("report references missing evidence or the wrong evidence type")

        observed: set[Kind] = {"observation", "monitoring"}
        engineering: set[Kind] = observed | {"canonical_definition", "document"}
        for fact in self.observed_facts:
            references(fact.evidence, observed)
        for event in self.event_timeline:
            references(event.evidence, {"observation"})
        for hypothesis in self.hypotheses:
            allowed: set[Kind] = (
                engineering
                if hypothesis.assessment == "supported"
                else (engineering | {"simulation"})
            )
            references(hypothesis.evidence, allowed)
            references(hypothesis.conflicting_evidence, engineering | {"simulation"})
        if self.likely_explanation is not None:
            references(self.likely_explanation.evidence, engineering)
        for finding in self.counterfactual_results:
            references([finding.simulated_evidence], {"simulation"})
            references(finding.historical_evidence, {"observation"})
