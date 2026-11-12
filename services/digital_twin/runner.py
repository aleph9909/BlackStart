"""Bounded local forks driven exclusively by detached checkpoints."""

import math
from bisect import bisect_left
from dataclasses import dataclass, replace
from uuid import uuid4

from packages.protocols.runtime import ProtocolRuntime
from services.digital_twin.checkpoint import Checkpoint, validate_faults
from services.fault_lab.experiment import Experiment, FaultState
from services.fault_lab.scenario import Category, Fault, fields, identifier, number
from services.simulator.controlled import ControlledSample
from services.simulator.scan import ScanState

MAX_HORIZON_S = 3600
MAX_BRANCHES = 8
MAX_TOTAL_SCANS = 10_000
MAX_INTERVENTIONS = 128


@dataclass(frozen=True)
class RequestChange:
    time_s: float
    values: tuple[tuple[str, bool | str | float], ...]


@dataclass(frozen=True)
class LoadChange:
    time_s: float
    heat_load_w: float


type Intervention = RequestChange | LoadChange | Fault


def _parse_intervention(source: object, index: int) -> Intervention:
    data = fields(source, {"time_s", "type", "parameters"}, {"id", "target", "end_time_s"})
    time = number(data["time_s"])
    kind = data["type"]
    params = data["parameters"]
    if kind in ("REQUEST", "LOAD"):
        if data.keys() != {"time_s", "type", "parameters"}:
            raise ValueError("REQUEST and LOAD accept time_s, type and parameters")
        if kind == "LOAD":
            return LoadChange(time, number(fields(params, {"heat_load_w"}, set())["heat_load_w"]))
        if not isinstance(params, dict) or not params:
            raise ValueError("REQUEST requires canonical request fields")
        values: list[tuple[str, bool | str | float]] = []
        for key, value in params.items():
            if not isinstance(key, str) or type(value) not in (bool, str, float, int):
                raise ValueError("invalid REQUEST field or scalar value")
            scalar = number(value) if type(value) in (int, float) else value
            values.append((key, scalar))
        return RequestChange(time, tuple(values))
    fault = Fault.parse(
        {
            "id": data.get("id", f"intervention-{index}"),
            "type": kind,
            "target": data.get("target"),
            "start": time,
            "end": data.get("end_time_s"),
            "parameters": params,
        }
    )
    if fault.category != Category.PHYSICAL:
        raise ValueError(
            "use REQUEST for operator intent and physical fault types for disturbances"
        )
    return fault


@dataclass(frozen=True)
class Branch:
    branch_id: str
    interventions: tuple[Intervention, ...]

    @classmethod
    def parse(cls, source: object) -> "Branch":
        data = fields(source, {"id", "interventions"}, set())
        operations = data["interventions"]
        if not isinstance(operations, list) or len(operations) > MAX_INTERVENTIONS:
            raise ValueError("interventions must be an array with at most 128 entries")
        return cls(
            identifier(data["id"]),
            tuple(_parse_intervention(entry, i) for i, entry in enumerate(operations)),
        )


@dataclass(frozen=True)
class BranchResult:
    execution_id: str
    branch: Branch
    samples: tuple[ControlledSample, ...]
    final: ScanState
    final_faults: FaultState


def _steps(checkpoint: Checkpoint, horizon_s: float, count: int) -> int:
    horizon = number(horizon_s)
    if not 0 < horizon <= MAX_HORIZON_S:
        raise ValueError("horizon_s must be positive and at most 3600")
    ratio = horizon / checkpoint.scan.simulation.dt_s
    if not math.isfinite(ratio) or ratio > MAX_TOTAL_SCANS + 1e-9:
        raise ValueError("forecast exceeds the total scan budget")
    steps = round(ratio)
    if steps < 1 or not math.isclose(ratio, steps, rel_tol=0, abs_tol=1e-9):
        raise ValueError("horizon must be a whole number of captured timesteps")
    if not 1 <= count <= MAX_BRANCHES or steps * count > MAX_TOTAL_SCANS:
        raise ValueError("use at most 8 branches and 10000 total forecast scans")
    return steps


def _prepare(
    checkpoint: Checkpoint, branch: Branch, steps: int
) -> tuple[FaultState, dict[int, dict[str, object]], dict[int, float]]:
    identifier(branch.branch_id)
    if len(branch.interventions) > MAX_INTERVENTIONS:
        raise ValueError("too many branch interventions")
    scan = checkpoint.scan
    initial = scan.completed_scans
    dt = scan.simulation.dt_s
    last = initial + steps
    grid = range(initial, last + 1)

    def index(time: float) -> int:
        if not initial * dt <= number(time) <= last * dt:
            raise ValueError("intervention outside forecast time range")
        return bisect_left(grid, time, key=lambda i: i * dt) + initial

    original = checkpoint.faults or FaultState("checkpoint", 0, scan.plant, (), ())
    faults: list[Fault] = []
    requests: dict[int, dict[str, object]] = {}
    loads: dict[int, float] = {}
    validator = ProtocolRuntime()
    for operation in branch.interventions:
        start = index(operation.start if isinstance(operation, Fault) else operation.time_s)
        if start >= last:
            raise ValueError("intervention must affect at least one forecast scan")
        if isinstance(operation, RequestChange):
            changes = dict(operation.values)
            slot = requests.setdefault(start, {})
            if not changes or len(changes) != len(operation.values) or slot.keys() & changes.keys():
                raise ValueError("duplicate request field at one forecast scan")
            try:
                validator.write(changes)
            except (KeyError, TypeError, PermissionError, ValueError) as exc:
                raise ValueError(f"invalid branch request: {exc}") from exc
            slot.update(changes)
        elif isinstance(operation, LoadChange):
            if start in loads or not 0 <= number(operation.heat_load_w) <= 2_000_000:
                raise ValueError("one load change per scan, between 0 and 2 MW")
            loads[start] = operation.heat_load_w
        else:
            if (
                operation.category != Category.PHYSICAL
                or operation.end is None
                or index(operation.end) <= start
            ):
                raise ValueError("physical fault must affect at least one forecast scan")
            faults.append(operation)
    combined = replace(original, pending=(*original.pending, *faults))
    validate_faults((*combined.active, *combined.pending))
    return combined, requests, loads


def run_branches(
    checkpoint: Checkpoint, branches: tuple[Branch, ...], horizon_s: float
) -> tuple[BranchResult, ...]:
    """Validate all plans, then run fresh controllers, clocks and bridges."""
    steps = _steps(checkpoint, horizon_s, len(branches))
    if len({b.branch_id for b in branches}) != len(branches):
        raise ValueError("branch IDs must be unique")
    plans = tuple(_prepare(checkpoint, b, steps) for b in branches)
    results: list[BranchResult] = []
    for branch, (faults, requests, loads) in zip(branches, plans, strict=True):
        experiment = Experiment.restore(checkpoint.scan, faults)
        samples = []
        for index in range(
            checkpoint.scan.completed_scans, checkpoint.scan.completed_scans + steps
        ):
            if index in loads:
                experiment.sim.config = replace(experiment.sim.config, heat_load_w=loads[index])
            samples.append(experiment.step(request=requests.get(index)).sample)
        results.append(
            BranchResult(
                str(uuid4()),
                branch,
                tuple(samples),
                experiment.sim.export_state(),
                experiment.export_fault_state(),
            )
        )
    return tuple(results)


def run_branch(checkpoint: Checkpoint, branch: Branch, horizon_s: float) -> BranchResult:
    return run_branches(checkpoint, (branch,), horizon_s)[0]
