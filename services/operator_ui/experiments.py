"""Bounded, detached experiments and durable browser job manifests."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, StringConstraints

from services.ai_investigator.forecast import ForecastArgs, Intervention
from services.ai_investigator.models import StrictModel
from services.digital_twin.checkpoint import Checkpoint, load_checkpoint
from services.digital_twin.report import LABEL, points, write_results
from services.digital_twin.runner import Branch, run_branches
from services.fault_lab import artifacts
from services.fault_lab.assertions import evaluate
from services.fault_lab.experiment import Experiment
from services.fault_lab.scenario import CATALOG, Scenario, load

type Kind = Literal["fault", "twin", "investigation"]
type Work = Callable[["Job"], Awaitable[dict[str, object]]]
type Trace = dict[str, float | str]
MAX_RETAINED_RUNS = 200
MAX_FILES = 8


class FaultInput(StrictModel):
    scenario: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")]
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)] = 42


class TwinInput(StrictModel):
    checkpoint_id: Annotated[UUID, Field(strict=False)]
    horizon_s: Annotated[float, Field(ge=1, le=300, allow_inf_nan=False)]
    kind: Literal["setpoint_c", "resistance_factor", "capacity_factor"]
    value: Annotated[float, Field(allow_inf_nan=False)]


@dataclass(frozen=True)
class Job:
    identity: UUID
    kind: Kind
    directory: Path
    created_at: str

    def update(self, status: str, phase: str, **values: object) -> None:
        target = self.directory / "job.json"
        staging = target.with_suffix(".tmp")
        staging.write_text(
            json.dumps(
                {
                    "id": str(self.identity),
                    "kind": self.kind,
                    "status": status,
                    "phase": phase,
                    "created_at": self.created_at,
                    **values,
                },
                allow_nan=False,
            )
        )
        staging.replace(target)


class Jobs:
    """One experiment at a time and one API worker per artifact volume."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.task: asyncio.Task[None] | None = None

    def recover(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for path in self.root.glob("*/job.json"):
            data = json.loads(path.read_text())
            if data["status"] == "running":
                job = Job(UUID(data["id"]), data["kind"], path.parent, data["created_at"])
                job.update("interrupted", "Service restarted. Run the experiment again if needed.")

    def submit(self, kind: Kind, work: Work) -> Job:
        if self.task is not None and not self.task.done():
            raise RuntimeError("An experiment or investigation is in progress.")
        if sum(1 for entry in self.root.iterdir() if entry.is_dir()) >= MAX_RETAINED_RUNS:
            raise RuntimeError("Artifact capacity reached. Archive runs before starting another.")
        identity = uuid4()
        job = Job(identity, kind, self.root / str(identity), datetime.now(UTC).isoformat())
        job.directory.mkdir(mode=0o700)
        job.update("running", "Preparing")
        self.task = asyncio.create_task(self._run(job, work))
        return job

    async def _run(self, job: Job, work: Work) -> None:
        try:
            result = await work(job)
            job.update("complete", "Complete", **result)
        except asyncio.CancelledError:
            job.update("interrupted", "Service shut down during this run.")
            raise
        except TimeoutError:
            job.update("failed", "The run exceeded its time limit.")
        except Exception as exc:
            job.update("failed", f"Execution failed ({type(exc).__name__}).")

    async def close(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


def scenario_catalog(native: bool) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for path in sorted(CATALOG.glob("*.json")):
        scenario, definition = load(str(path))
        result.append(
            {
                "id": scenario.scenario_id,
                "steps": scenario.config.steps,
                "infrastructure": scenario.infrastructure,
                "definition": definition,
                "available": native or scenario.infrastructure in {"none", "protocols"},
            }
        )
    return result


def approved_paths(root: Path, starter: Path) -> tuple[Path, ...]:
    return (*((starter,) if starter.is_file() else ()), *sorted(root.glob("*.json"))[:7])


def checkpoint_info(checkpoint: Checkpoint, starter: bool) -> dict[str, object]:
    return {
        "id": checkpoint.checkpoint_id,
        "origin": (
            "Detached baseline_normal starter scenario" if starter else "Operator-approved file"
        ),
        "checkpoint": checkpoint.document(),
    }


def fault_trace(experiment: Experiment) -> list[Trace]:
    trace: list[Trace] = []
    for scan in experiment.scans:
        sample = scan.sample
        transition = sample.physical.transition
        trace.append(
            {
                "time_s": sample.physical.end_time_s,
                "chws_c": transition.next_state.supply_temperature_k - 273.15,
                "chwr_c": transition.next_state.return_temperature_k - 273.15,
                "flow_kg_s": transition.observations.pump.water_flow_kg_s,
                "cooling_kw": transition.observations.chiller.cooling_power_w / 1000,
                "pump_state": sample.control.state.pump.state.value,
                "chiller_state": sample.control.state.chiller.state.value,
                "alarms": ", ".join(
                    alarm.identity for alarm in sample.control.alarms if alarm.active
                ),
            }
        )
    stride = max(1, len(trace) // 240)
    # Preserve every alarm/state transition in addition to regular chart samples.
    state_keys = ("pump_state", "chiller_state", "alarms")
    return [
        row
        for index, row in enumerate(trace)
        if index % stride == 0
        or index == len(trace) - 1
        or any(row[key] != trace[index - 1][key] for key in state_keys)
    ]


async def fault(job: Job, scenario: Scenario, definition: object, seed: int) -> dict[str, object]:
    experiment = Experiment(scenario, seed)
    job.update("running", "Executing isolated simulation")
    error = None
    try:
        async with asyncio.timeout(150):
            if scenario.infrastructure == "none":
                for index in range(scenario.config.steps):
                    experiment.step()
                    if index % 32 == 0:
                        await asyncio.sleep(0)
            else:
                from services.fault_lab.network import NetworkLab

                async with asyncio.TaskGroup() as tasks:
                    runner = tasks.create_task(NetworkLab(experiment, job.directory).run())
                    while not runner.done():
                        job.update(
                            "running",
                            "Executing isolated network experiment",
                            progress=min(99, len(experiment.scans) * 100 // scenario.config.steps),
                        )
                        await asyncio.wait((runner,), timeout=0.5)
    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, asyncio.CancelledError):
            raise
        error = f"Experiment did not finish ({type(exc).__name__})."
    finally:
        experiment.finish()
    checks = [evaluate(experiment, assertion) for assertion in scenario.checks]
    passed = artifacts.write(job.directory, experiment, definition, checks, error)
    return {
        "scenario": scenario.scenario_id,
        "experiment_run_id": experiment.run_id,
        "outcome": "PASS" if passed else "FAIL",
        "error": error,
        "progress": 100,
        "assertions": [asdict(check) for check in checks],
        "trace": fault_trace(experiment),
        "files": [
            "report.md",
            "manifest.json",
            "scenario.json",
            "physical_trace.jsonl",
            "reported_trace.jsonl",
            "observed_trace.jsonl",
            "fault_events.jsonl",
            "assertions.json",
        ],
    }


def prepare_twin(
    request: TwinInput, paths: tuple[Path, ...]
) -> tuple[Checkpoint, tuple[Branch, ...]]:
    checkpoint = next(
        (
            item
            for path in paths
            if (item := load_checkpoint(path)).checkpoint_id == str(request.checkpoint_id)
        ),
        None,
    )
    if checkpoint is None:
        raise ValueError("Checkpoint is outside the operator-approved registry.")
    duration = request.horizon_s if request.kind != "setpoint_c" else None
    intervention = Intervention(kind=request.kind, value=request.value, at_s=0, duration_s=duration)
    forecast = ForecastArgs(
        checkpoint_id=request.checkpoint_id,
        horizon_s=request.horizon_s,
        alternatives=[intervention],
    )
    dt = checkpoint.scan.simulation.dt_s
    count = forecast.horizon_s / dt
    if not 1 <= count <= 300 or abs(count - round(count)) > 1e-8:
        raise ValueError("Choose a horizon aligned to this checkpoint, up to 300 scans.")
    operation = intervention.operation(checkpoint.scan.completed_scans * dt)
    return checkpoint, (
        Branch("baseline", ()),
        Branch.parse({"id": "alternative", "interventions": [operation]}),
    )


async def twin(
    job: Job, checkpoint: Checkpoint, branches: tuple[Branch, ...], horizon_s: float
) -> dict[str, object]:
    job.update("running", "Comparing detached simulation branches")
    results = await asyncio.to_thread(run_branches, checkpoint, branches, horizon_s)
    path = await asyncio.to_thread(
        write_results, job.directory, "comparison", checkpoint, horizon_s, results
    )
    files = ["comparison.csv", "comparison.json", "manifest.json", "report.md"]
    files = [name for name in files if (path / name).is_file()]
    for name in files:
        (path / name).replace(job.directory / name)
    traces: dict[str, list[Trace]] = {
        branch.branch.branch_id: [
            {
                "time_s": point.end_s,
                "chws_c": point.chws_k - 273.15,
                "chwr_c": point.chwr_k - 273.15,
                "flow_kg_s": point.flow_kg_s,
                "cooling_kw": point.actual_cooling_w / 1000,
                "demand_kw": point.requested_cooling_w / 1000,
                "pump_state": point.pump_state,
                "chiller_state": point.chiller_state,
                "alarms": point.alarms_active,
            }
            for point in points(branch)
        ]
        for branch in results
    }
    return {
        "label": LABEL,
        "checkpoint_id": checkpoint.checkpoint_id,
        "traces": traces,
        "summary": json.loads((job.directory / "comparison.json").read_text()),
        "files": files,
    }
