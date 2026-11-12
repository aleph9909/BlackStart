"""Exercise the authoritative runtime, exact replay and two isolated alternatives."""

import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from packages.control.equipment import EquipmentState
from services.digital_twin.checkpoint import capture_checkpoint, load_checkpoint, save_checkpoint
from services.digital_twin.report import trace_digest, write_results
from services.digital_twin.runner import Branch, run_branches
from services.fault_lab.experiment import Experiment
from services.fault_lab.scenario import load


def _require(passed: bool, explanation: str) -> None:
    if not passed:
        raise RuntimeError(explanation)


def demonstrate(output: Path) -> Path:
    scenario, _ = load("baseline_normal")
    live = Experiment(scenario, 42)
    for _ in range(400):
        live.step()
    checkpoint = capture_checkpoint(live)
    _require(checkpoint.scan.control.chiller.state == EquipmentState.RUNNING, "plant did not start")
    directory = output / "demo" / str(uuid4())
    path = directory / "checkpoints" / "plant_0400.json"
    save_checkpoint(checkpoint, path)
    branches = (
        Branch("baseline", ()),
        Branch.parse(
            {
                "id": "higher_setpoint",
                "interventions": [
                    {"time_s": 450, "type": "REQUEST", "parameters": {"control.chws.setpoint": 8}},
                ],
            }
        ),
        Branch.parse(
            {
                "id": "restriction",
                "interventions": [
                    {
                        "id": "restriction",
                        "time_s": 450,
                        "end_time_s": 480,
                        "type": "HYDRAULIC_RESTRICTION",
                        "target": "loop",
                        "parameters": {"resistance_factor": 35},
                    }
                ],
            }
        ),
    )
    baseline, higher, restricted = run_branches(checkpoint, branches, 300)
    _require(capture_checkpoint(live).fingerprint == checkpoint.fingerprint, "live state changed")
    actual = tuple(live.step().sample for _ in range(300))
    _require(
        actual == baseline.samples
        and live.sim.export_state() == baseline.final
        and live.export_fault_state() == baseline.final_faults,
        "baseline continuation diverged",
    )
    normal = baseline.samples[-1]
    raised = higher.samples[-1]
    _require(
        raised.control.pid.setpoint > normal.control.pid.setpoint
        and raised.physical.transition.next_state.supply_temperature_k
        > normal.physical.transition.next_state.supply_temperature_k,
        "setpoint branch did not change control and temperature",
    )
    affected = restricted.samples[50]
    flow = affected.physical.transition.observations.pump.water_flow_kg_s
    _require(
        flow < checkpoint.scan.controller.minimum_flow_kg_s
        and affected.control.interlocks.loss_of_flow
        and affected.control.inputs.chiller_command.value == 0
        and affected.control.state.chiller.state == EquipmentState.FAULTED
        and restricted.final.control.chiller.state == EquipmentState.FAULTED,
        "restriction did not preserve same-scan protection and latch",
    )
    _require(load_checkpoint(path) == checkpoint, "checkpoint JSON changed state")
    child = subprocess.run(
        [
            sys.executable,
            "-m",
            "services.digital_twin",
            "run",
            "--checkpoint",
            str(path),
            "--horizon-s",
            "300",
            "--output",
            str(directory / "restart"),
        ],
        check=True,
        text=True,
        capture_output=True,
    )
    child_result = Path(child.stdout.strip())
    metadata = json.loads((child_result / "branches.json").read_text())
    digest = trace_digest(actual)
    _require(metadata[0]["trace_sha256"] == digest, "fresh process continuation diverged")
    report = write_results(
        directory / "results", "full_stack", checkpoint, 300, (baseline, higher, restricted)
    )
    (directory / "acceptance.json").write_text(
        json.dumps(
            {
                "status": "PASS",
                "checkpoint_fingerprint": checkpoint.fingerprint,
                "scans": len(actual),
                "trace_sha256": digest,
                "live_continuation_exact": True,
                "cross_process_exact": True,
                "live_unchanged_by_branches": True,
                "restriction_flow_kg_s": flow,
                "report": str(report / "report.md"),
            },
            indent=2,
        )
        + "\n"
    )
    return directory
