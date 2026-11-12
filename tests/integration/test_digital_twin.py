"""Exact engineering replay through the real controlled runtime and CLI."""

import ast
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree

import pytest

from packages.control.equipment import EquipmentState
from packages.physics import ChilledWaterPlant
from packages.protocols.runtime import ProtocolRuntime
from services.digital_twin.checkpoint import (
    capture_checkpoint,
    load_checkpoint,
    save_checkpoint,
)
from services.digital_twin.report import trace_digest
from services.digital_twin.runner import Branch, run_branch, run_branches
from services.fault_lab.experiment import Experiment
from services.fault_lab.scenario import load
from services.industrial_protocols.runtime import IndustrialSimulation
from services.simulator.runner import SimulationConfig

RUN = {"request.run": True}
STOP_RESET = {"request.run": False, "request.reset": True, "request.mode": "AUTO"}
MANUAL_TRIP = {
    "request.mode": "MANUAL",
    "pump.p101.manual_request": 0.0,
    "chiller.ch01.manual_request": 100.0,
}


def request(time, values):
    return {"time_s": time, "type": "REQUEST", "parameters": values}


def load_change(time, watts):
    return {"time_s": time, "type": "LOAD", "parameters": {"heat_load_w": watts}}


def fault(time, end, kind, target, **parameters):
    return {
        "time_s": time,
        "end_time_s": end,
        "type": kind,
        "target": target,
        "parameters": parameters,
    }


def branch(name, *interventions):
    return Branch.parse({"id": name, "interventions": list(interventions)})


def advance(sim, count):
    return tuple(sim.step() for _ in range(count))


def running():
    bridge = ProtocolRuntime()
    live = IndustrialSimulation(bridge)
    bridge.write(RUN)
    advance(live, 400)
    return live


@pytest.mark.parametrize(
    ("capture_at", "pump", "chiller"),
    [
        (0, "OFF", "OFF"),
        (2, "STARTING", "OFF"),
        (6, "RUNNING", "STARTING"),
        (400, "RUNNING", "RUNNING"),
        (401, "RUNNING", "STOPPING"),
        (405, "STOPPING", "OFF"),
    ],
)
def test_exact_replay_at_each_equipment_boundary(capture_at, pump, chiller):
    live = IndustrialSimulation(ProtocolRuntime())
    if capture_at:
        live.runtime.write(RUN)
        advance(live, min(capture_at, 400))
    if capture_at > 400:
        live.runtime.write({"request.run": False})
        advance(live, capture_at - 400)
    cp = capture_checkpoint(live)
    assert cp.scan.control.pump.state.value == pump
    assert cp.scan.control.chiller.state.value == chiller
    expected = advance(live, 30)
    restored = run_branch(cp, branch("baseline"), 30)
    assert restored.samples == expected
    assert restored.final == live.export_state()


def test_regulating_pid_memory_derivative_tracking_and_antiwindup():
    source = IndustrialSimulation(ProtocolRuntime())
    initial = source.export_state()
    custom = replace(
        initial,
        controller=replace(
            initial.controller,
            pid=replace(initial.controller.pid, kd=0.3),
        ),
    )
    live = IndustrialSimulation(ProtocolRuntime(pending=custom.pending), state=custom)
    live.runtime.write(RUN)
    advance(live, 400)
    checkpoint = capture_checkpoint(live)
    assert checkpoint.scan.control.pid.integral != 0
    assert checkpoint.scan.control.pid.previous_pv is not None
    changes = {
        405: {"request.mode": "MANUAL", "chiller.ch01.manual_request": 30.0},
        410: {"request.mode": "AUTO", "control.chws.setpoint": 4.0},
    }
    planned = branch(
        "transfer",
        *(request(at, value) for at, value in changes.items()),
        load_change(420, 900_000),
    )
    expected = []
    for scan in range(400, 480):
        if scan in changes:
            live.runtime.write(changes[scan])
        if scan == 420:
            live.config = replace(live.config, heat_load_w=900_000)
        expected.append(live.step())
    result = run_branch(checkpoint, planned, 80)
    assert result.samples == tuple(expected)
    assert result.final == live.export_state()
    assert any(s.control.pid.tracking for s in result.samples)
    assert any(s.control.pid.d_term != 0 for s in result.samples)
    assert any(s.control.pid.output == 1 for s in result.samples)


def test_reset_pending_capture_latch_and_branch_nonmutation():
    live = running()
    live.runtime.write(MANUAL_TRIP)
    trip = live.step()
    assert trip.control.interlocks.loss_of_flow
    assert trip.control.inputs.chiller_command.value == 0
    live.runtime.write({"request.reset": True})
    cp = capture_checkpoint(live)
    stay, recover = run_branches(
        cp,
        (
            branch("stay"),
            branch("recover", request(403, STOP_RESET), request(415, RUN)),
        ),
        40,
    )
    assert stay.samples[0].control.request.reset is True
    assert stay.samples[1].control.request.reset is False
    assert stay.final.control.chiller.state == EquipmentState.FAULTED
    assert recover.final.control.chiller.state == EquipmentState.RUNNING
    assert recover.samples[2].control.request.reset is True
    assert not recover.samples[2].control.request.run
    assert live.export_state() == cp.scan
    assert live.step() == stay.samples[0]


def test_branch_order_noop_and_independent_thermal_hydraulic_futures():
    live = running()
    cp = capture_checkpoint(live)
    empty = tuple(branch(x) for x in ("first", "second", "third"))
    first = run_branches(cp, empty, 300)
    reverse = run_branches(cp, empty[::-1], 300)
    assert len({r.execution_id for r in (*first, *reverse)}) == 6
    assert all(r.samples == first[0].samples and r.final == first[0].final for r in reverse)
    baseline, setpoint, heat, capacity, restriction, manual = run_branches(
        cp,
        (
            branch("baseline"),
            branch("setpoint", request(420, {"control.chws.setpoint": 8})),
            branch("heat", load_change(420, 450_000)),
            branch(
                "capacity", fault(420, 510, "CHILLER_CAPACITY_DERATE", "CH-01", capacity_factor=0.4)
            ),
            branch(
                "restriction",
                fault(420, 510, "HYDRAULIC_RESTRICTION", "loop", resistance_factor=35),
            ),
            branch("manual", request(420, MANUAL_TRIP)),
        ),
        300,
    )
    assert all(r.samples[:20] == baseline.samples[:20] for r in (setpoint, heat, capacity, manual))
    assert setpoint.samples[20].control.pid.setpoint == 281.15
    assert heat.samples[20].physical.transition.inputs.heat_load_w == 450_000
    assert (
        max(
            s.physical.transition.observations.chiller.cooling_power_w
            for s in capacity.samples[20:110]
        )
        <= 200_000
    )
    for variant in (restriction, manual):
        affected = variant.samples[20]
        assert affected.control.interlocks.loss_of_flow
        assert not affected.control.permissives.minimum_flow
        assert affected.control.inputs.chiller_command.value == 0
        assert variant.final.control.chiller.state == EquipmentState.FAULTED
    assert all(not s.control.interlocks.tripped for s in baseline.samples)
    assert capture_checkpoint(live).fingerprint == cp.fingerprint
    assert advance(live, 300) == baseline.samples


def test_active_fault_inherited_clear_and_fresh_process(tmp_path):
    original = Experiment(load("hydraulic_restriction_trip")[0], 42)
    for _ in range(420):
        original.step()
    cp = capture_checkpoint(original)
    assert cp.faults is not None
    assert tuple(f.end for f in cp.faults.active) == (435,)
    assert cp.scan.control.chiller.state == EquipmentState.FAULTED
    assert cp.scan.plant.hydraulic_loop != cp.faults.baseline.hydraulic_loop
    fork_a = Experiment.restore(cp.scan, cp.faults)
    fork_b = Experiment.restore(cp.scan, cp.faults)
    for attribute in ("sim", "runtime", "active", "scans", "events"):
        assert getattr(fork_a, attribute) is not getattr(fork_b, attribute)
    for attribute in ("plant", "controller", "clock"):
        assert getattr(fork_a.sim, attribute) is not getattr(fork_b.sim, attribute)
    cp_path = tmp_path / "active.json"
    save_checkpoint(cp, cp_path)
    restored = load_checkpoint(cp_path)
    assert restored == cp
    baseline, alternative = run_branches(
        restored,
        (
            branch("baseline"),
            branch("other_future", fault(435, 445, "PUMP_DEGRADATION", "P-101", head_factor=0.8)),
        ),
        80,
    )
    assert capture_checkpoint(original).fingerprint == cp.fingerprint
    expected = tuple(original.step().sample for _ in range(80))
    assert baseline.samples == expected and baseline.final == original.sim.export_state()
    assert baseline.final_faults == original.export_fault_state()
    assert alternative.samples[:15] == baseline.samples[:15]
    assert alternative.samples[15].physical != baseline.samples[15].physical
    assert baseline.samples[15].physical.transition.observations.pump.water_flow_kg_s == 16
    assert baseline.samples[15].control.state.chiller.state == EquipmentState.FAULTED
    assert baseline.final.control.chiller.state == EquipmentState.RUNNING
    child = subprocess.run(
        [
            sys.executable,
            "-m",
            "services.digital_twin",
            "run",
            "--checkpoint",
            str(cp_path),
            "--horizon-s",
            "80",
            "--output",
            str(tmp_path / "child"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    output = Path(child.stdout.strip())
    assert json.loads((output / "branches.json").read_text())[0]["trace_sha256"] == trace_digest(
        expected
    )


def test_numerics_and_shared_flow_calculation():
    cp = capture_checkpoint(running())
    result = run_branch(
        cp,
        branch(
            "restriction", fault(400, 410, "HYDRAULIC_RESTRICTION", "loop", resistance_factor=35)
        ),
        20,
    )
    cfg = cp.scan.plant
    restricted = ChilledWaterPlant(
        replace(
            cfg,
            hydraulic_loop=replace(
                cfg.hydraulic_loop,
                system_resistance_s2_m5=35 * cfg.hydraulic_loop.system_resistance_s2_m5,
            ),
        )
    )
    for i, sample in enumerate(result.samples):
        p = sample.physical.transition
        before, after = p.previous_state, p.next_state
        plant = restricted if i < 10 else ChilledWaterPlant(cfg)
        assert p.observations.pump == plant.operating_point(p.inputs.pump_command)
        delta = cfg.water_specific_heat_j_per_kg_k * (
            cfg.supply_thermal_mass_kg * (after.supply_temperature_k - before.supply_temperature_k)
            + cfg.return_thermal_mass_kg
            * (after.return_temperature_k - before.return_temperature_k)
        )
        assert delta == pytest.approx(
            (p.inputs.heat_load_w - p.observations.chiller.cooling_power_w)
            * cp.scan.simulation.dt_s,
            abs=1e-6,
        )
    assert result.samples[0].control.interlocks.loss_of_flow
    assert result.samples[0].control.inputs.chiller_command.value == 0


def test_decimal_clock_remains_exact_across_serialization(tmp_path):
    live = IndustrialSimulation(ProtocolRuntime(), SimulationConfig(dt_s=0.1))
    live.runtime.write(RUN)
    advance(live, 351)
    cp = capture_checkpoint(live)
    path = tmp_path / "decimal.json"
    save_checkpoint(cp, path)
    branch_result = run_branch(load_checkpoint(path), branch("baseline"), 2.3)
    assert branch_result.samples == advance(live, 23)
    assert branch_result.final == live.export_state()


def test_twin_runtime_cannot_import_transport_or_history():
    roots = [
        Path("services/digital_twin"),
        Path("services/fault_lab/experiment.py"),
        Path("services/simulator/scan.py"),
        Path("packages/protocols/runtime.py"),
    ]
    prohibited = (
        "opcua",
        "modbus",
        "mqtt",
        "asyncua",
        "pymodbus",
        "socket",
        "telemetry",
        "edge",
        "observability",
        "industrial_protocols",
        "asyncpg",
    )
    for root in roots:
        for file in root.glob("*.py") if root.is_dir() else (root,):
            for node in ast.walk(ast.parse(file.read_text())):
                names = (
                    [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else [alias.name for alias in node.names]
                    if isinstance(node, ast.Import)
                    else []
                )
                assert all(not set(name.split(".")) & set(prohibited) for name in names)


def test_cli_demo_publishes_actual_artifacts(tmp_path):
    import os

    if os.environ.get("BLACKSTART_REQUIRE_OBSERVABILITY_TESTS") == "1":
        root = Path("artifacts/observability/twin")
    else:
        root = tmp_path
    command = [sys.executable, "-m", "services.digital_twin", "demo", "--output", str(root)]
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    directory = Path(result.stdout.strip().removeprefix("PASS "))
    evidence = json.loads((directory / "acceptance.json").read_text())
    assert evidence["status"] == "PASS" and evidence["cross_process_exact"] is True
    report = Path(evidence["report"])
    manifest = json.loads(report.with_name("manifest.json").read_text())
    assert manifest["checkpoint_fingerprint"] == evidence["checkpoint_fingerprint"]
    assert len(report.with_name("comparison.csv").read_text().splitlines()) == 901
    svg = ElementTree.parse(report.with_name("comparison.svg"))
    assert svg.getroot().tag.endswith("svg")
    summary = json.loads(report.with_name("comparison.json").read_text())["branches"]
    assert summary["restriction"]["first_trip_s"] == 450
    assert summary["restriction"]["minimum_flow_kg_s"] < 5
    assert summary["higher_setpoint"]["final_chws_k"] > summary["baseline"]["final_chws_k"]
