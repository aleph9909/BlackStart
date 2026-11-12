"""Validate checkpoint compatibility and declarative forecast boundaries."""

import hashlib
import json

import pytest

from packages.protocols.runtime import ProtocolRuntime
from services.digital_twin.checkpoint import (
    Checkpoint,
    canonical,
    capture_checkpoint,
    load_checkpoint,
)
from services.digital_twin.runner import Branch, run_branch, run_branches
from services.fault_lab.experiment import Experiment
from services.fault_lab.scenario import load
from services.simulator.scan import ControlledScan


def checkpoint():
    return capture_checkpoint(ControlledScan(ProtocolRuntime()))


def resign(raw):
    fields = ("schema_version", "model_version", "scan", "faults")
    raw["fingerprint"] = hashlib.sha256(canonical({key: raw[key] for key in fields})).hexdigest()
    raw["checksum"] = hashlib.sha256(
        canonical({key: value for key, value in raw.items() if key != "checksum"})
    ).hexdigest()


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("schema_version", 2, "unsupported checkpoint"),
        ("model_version", "other", "incompatible simulation model"),
        ("fingerprint", "a" * 64, "fingerprint mismatch"),
        ("source_revision", "another_revision", "checksum mismatch"),
    ],
)
def test_rejects_unsupported_or_corrupt_checkpoint(field, value, message):
    raw = json.loads(canonical(checkpoint().document()))
    raw[field] = value
    with pytest.raises(ValueError, match=message):
        Checkpoint.parse(raw)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("physical", "supply_temperature_k"), -1, "supply_temperature_k"),
        (("control", "mode"), "REMOTE", "unknown enum"),
        (("control", "pump", "state"), "OVERRIDDEN", "unknown enum"),
        (("control", "pid", "previous_pv"), -5, "invalid PID"),
        (("control", "high_alarm", "pending_s"), -1, "invalid alarm"),
        (("controller", "pid", "sample_time_s"), 0.5, "sample time"),
        (("simulation", "dt_s"), 20, "sample time"),
        (("pending", "boundary_s"), 2, "clock and scan boundary"),
    ],
)
def test_rejects_invalid_resigned_dynamic_state(path, value, message):
    raw = json.loads(canonical(checkpoint().document()))
    parent = raw["scan"]
    for part in path[:-1]:
        parent = parent[part]
    parent[path[-1]] = value
    resign(raw)
    with pytest.raises(ValueError, match=message):
        Checkpoint.parse(raw)


def test_missing_fields_and_untrusted_files_fail(tmp_path):
    raw = json.loads(canonical(checkpoint().document()))
    del raw["scan"]["control"]["pid"]["integral"]
    resign(raw)
    with pytest.raises(ValueError, match="expected fields"):
        Checkpoint.parse(raw)
    file = tmp_path / "duplicate.json"
    file.write_text('{"schema_version": 1, "schema_version": 1}')
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_checkpoint(file)
    file.write_bytes(b" " * 1_048_577)
    with pytest.raises(ValueError, match="input limit"):
        load_checkpoint(file)


@pytest.mark.parametrize("name", ["chws_sensor_freeze", "chws_sensor_noise", "chws_sensor_bias"])
def test_active_and_pending_sensor_captures_are_explicitly_rejected(name):
    experiment = Experiment(load(name)[0], 42)
    with pytest.raises(ValueError, match="sensor faults"):
        capture_checkpoint(experiment)
    for _ in range(420):
        experiment.step()
    with pytest.raises(ValueError, match="sensor faults"):
        capture_checkpoint(experiment)
    with pytest.raises(ValueError, match="owning fault experiment"):
        capture_checkpoint(experiment.sim)
    for _ in range(30):
        experiment.step()
    assert capture_checkpoint(experiment).faults.active == ()


def test_network_scenario_capture_rejected():
    experiment = Experiment(load("opcua_disconnect_recover")[0], 42)
    with pytest.raises(ValueError, match="network infrastructure"):
        capture_checkpoint(experiment)


@pytest.mark.parametrize(
    "parameters",
    [
        {"control.chws.setpoint": 99},
        {"request.run": 1},
        {"request.mode": "remote"},
        {"pump.p101.command": 10},
        {"chiller.ch01.manual_request": -1},
    ],
)
def test_branch_uses_existing_operator_validation(parameters):
    branch = Branch.parse(
        {
            "id": "branch",
            "interventions": [{"time_s": 0, "type": "REQUEST", "parameters": parameters}],
        }
    )
    with pytest.raises(ValueError, match="invalid branch request"):
        run_branch(checkpoint(), branch, 30)


def test_time_grid_conflicts_and_resource_limits():
    cp = checkpoint()
    with pytest.raises(ValueError, match="whole number"):
        run_branch(cp, Branch("baseline", ()), 0.1)
    with pytest.raises(ValueError, match="horizon"):
        run_branch(cp, Branch("baseline", ()), 10_000)
    with pytest.raises(ValueError, match="total forecast scans"):
        run_branches(cp, tuple(Branch(f"branch-{i}", ()) for i in range(8)), 1500)
    with pytest.raises(ValueError, match="at most 8 branches"):
        run_branches(cp, tuple(Branch(f"branch-{i}", ()) for i in range(9)), 30)
    pulse = {"time_s": 2.2, "type": "REQUEST", "parameters": {"request.run": True}}
    definition = {
        "id": "ordered",
        "interventions": [
            pulse,
            {"time_s": 2.9, "type": "REQUEST", "parameters": {"request.mode": "MANUAL"}},
        ],
    }
    result = run_branch(cp, Branch.parse(definition), 20)
    assert not result.samples[2].control.request.run
    assert result.samples[3].control.request.run
    assert result.samples[3].control.request.mode.value == "MANUAL"
    definition["interventions"].append(dict(pulse, time_s=2.8))
    with pytest.raises(ValueError, match="duplicate request field"):
        run_branch(cp, Branch.parse(definition), 20)


def test_physical_overlaps_rejected_even_with_inherited_fault():
    experiment = Experiment(load("hydraulic_restriction_trip")[0], 1)
    for _ in range(420):
        experiment.step()
    cp = capture_checkpoint(experiment)
    overlapping = Branch.parse(
        {
            "id": "branch",
            "interventions": [
                {
                    "time_s": 430,
                    "end_time_s": 445,
                    "type": "HYDRAULIC_RESTRICTION",
                    "target": "loop",
                    "parameters": {"resistance_factor": 10},
                }
            ],
        }
    )
    with pytest.raises(ValueError, match="overlapping physical faults"):
        run_branch(cp, overlapping, 100)


def test_matching_controller_timestep_still_requires_numerical_stability():
    raw = json.loads(canonical(checkpoint().document()))
    raw["scan"]["simulation"]["dt_s"] = 20
    raw["scan"]["controller"]["pid"]["sample_time_s"] = 20
    resign(raw)
    with pytest.raises(ValueError, match="passive mixing"):
        Checkpoint.parse(raw)
