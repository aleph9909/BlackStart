"""The sole simulator integration. The tool can reach only detached Phase 8 state."""

import math
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from services.ai_investigator.models import StrictModel
from services.digital_twin.checkpoint import Checkpoint, load_checkpoint
from services.digital_twin.report import points, summary, trace_digest
from services.digital_twin.runner import Branch, run_branches

MAX_SCANS = 1500
MAX_FORECASTS = 3


class CheckpointArgs(StrictModel):
    checkpoint_id: UUID


class Intervention(StrictModel):
    kind: Literal["setpoint_c", "capacity_factor", "resistance_factor", "reset_pulse"]
    at_s: Annotated[float, Field(ge=0, le=300)]
    duration_s: Annotated[float, Field(gt=0, le=300)] | None
    value: float | None

    def operation(self, start: float) -> dict[str, object]:
        time = start + self.at_s
        if self.kind in {"setpoint_c", "reset_pulse"}:
            if self.duration_s is not None:
                raise ValueError("request changes cannot have a duration")
            if self.kind == "setpoint_c":
                if self.value is None or not 4 <= self.value <= 20:
                    raise ValueError("setpoint must be 4-20 °C")
                changes: dict[str, object] = {"control.chws.setpoint": self.value}
            else:
                if self.value is not None:
                    raise ValueError("reset pulse has no numeric value")
                changes = {"request.reset": True}
            return {"time_s": time, "type": "REQUEST", "parameters": changes}
        if self.duration_s is None or self.value is None:
            raise ValueError("physical disturbances require a duration and factor")
        kind, target = (
            ("CHILLER_CAPACITY_DERATE", "CH-01")
            if self.kind == "capacity_factor"
            else ("HYDRAULIC_RESTRICTION", "loop")
        )
        return {
            "time_s": time,
            "end_time_s": time + self.duration_s,
            "type": kind,
            "target": target,
            "parameters": {self.kind: self.value},
        }


class ForecastArgs(CheckpointArgs):
    horizon_s: Annotated[float, Field(gt=0, le=300)]
    alternatives: Annotated[list[Intervention], Field(min_length=1, max_length=3)]


class Forecasts:
    def __init__(self, approved: tuple[Path, ...] = ()) -> None:
        if len(approved) > 8:
            raise ValueError("at most eight operator-approved checkpoints are supported")
        self._checkpoints: dict[UUID, Checkpoint] = {}
        for path in approved:
            checkpoint = load_checkpoint(path)
            if checkpoint.faults is not None and (
                checkpoint.faults.active or checkpoint.faults.pending
            ):
                raise ValueError("approved checkpoints must exclude active or scheduled faults")
            identity = UUID(checkpoint.checkpoint_id)
            if identity in self._checkpoints:
                raise ValueError("duplicate approved checkpoint")
            self._checkpoints[identity] = checkpoint

    def ids(self) -> list[str]:
        return [str(identity) for identity in self._checkpoints]

    def _get(self, identity: UUID) -> Checkpoint:
        if identity not in self._checkpoints:
            raise ValueError("checkpoint is outside the approved registry")
        return self._checkpoints[identity]

    def inspect(self, args: CheckpointArgs) -> dict[str, object]:
        checkpoint = self._get(args.checkpoint_id)
        scan = checkpoint.scan
        return {
            "checkpoint_id": checkpoint.checkpoint_id,
            "fingerprint": checkpoint.fingerprint,
            "source_revision": checkpoint.source_revision,
            "schema_version": 1,
            "simulation_time_s": scan.time_s,
            "dt_s": scan.simulation.dt_s,
            "chiller_state": scan.control.chiller.state.value,
            "pending_run": scan.pending.request.run,
        }

    def run(self, args: ForecastArgs, remaining_scans: int) -> tuple[dict[str, object], int]:
        checkpoint = self._get(args.checkpoint_id)
        scan = checkpoint.scan
        count = args.horizon_s / scan.simulation.dt_s
        if not math.isfinite(count) or count > remaining_scans:
            raise ValueError("forecast exceeds the investigation scan budget")
        scans = round(count) * (1 + len(args.alternatives))
        if scans > remaining_scans:
            raise ValueError("forecast exceeds the investigation scan budget")
        origin = scan.completed_scans * scan.simulation.dt_s
        operations = [item.operation(origin) for item in args.alternatives]
        branches = (
            Branch("baseline", ()),
            *(
                Branch.parse({"id": f"alternative-{i}", "interventions": [op]})
                for i, op in enumerate(operations, 1)
            ),
        )
        results = run_branches(checkpoint, branches, args.horizon_s)
        return {
            "checkpoint": self.inspect(args),
            "artifact": "counterfactuals.json",
            "horizon_s": args.horizon_s,
            "time_domain": "simulation_seconds",
            "branches": [
                {
                    "branch": item.branch.branch_id,
                    "execution_id": item.execution_id,
                    "trace_sha256": trace_digest(item.samples),
                    "intervention": None if index == 0 else operations[index - 1],
                    "summary": summary(checkpoint, item, points(item)),
                }
                for index, item in enumerate(results)
            ],
        }, scans
