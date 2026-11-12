"""Deterministic behavior through the public scenario and scan boundaries."""

import json
import math
from dataclasses import replace

import pytest

from packages.control import PlantControlRequest
from packages.domain import PumpCommand
from packages.physics import ChilledWaterPlant
from packages.protocols.tags import Quality
from services.fault_lab.__main__ import run
from services.fault_lab.assertions import evaluate
from services.fault_lab.experiment import EventType, Experiment
from services.fault_lab.scenario import CATALOG, Scenario, load
from services.simulator.controlled import ControlChange, run_controlled_simulation

LOCAL = [
    path.stem
    for path in sorted(CATALOG.glob("*.json"))
    if load(str(path))[0].infrastructure == "none"
]


def execute(name, seed=42):
    experiment = Experiment(load(name)[0], seed)
    for _ in range(experiment.scenario.config.steps):
        experiment.step()
    experiment.finish()
    return experiment


@pytest.mark.parametrize("name", LOCAL)
def test_each_deterministic_scenario_asserts_actual_outcomes(name):
    experiment = execute(name)
    results = [evaluate(experiment, check) for check in experiment.scenario.checks]
    assert all(result.passed for result in results), results


def test_baseline_is_exact_phase_two_equivalence():
    experiment = execute("baseline_normal")
    reference = run_controlled_simulation(
        experiment.scenario.config,
        schedule=(
            ControlChange(0, PlantControlRequest(), 300_000),
            ControlChange(10, PlantControlRequest(run=True), 300_000),
        ),
    )
    assert tuple(s.sample for s in experiment.scans) == reference


@pytest.mark.parametrize("kind", ["bias", "drift", "freeze", "dropout", "noise"])
def test_reporting_cannot_change_physics_or_control(kind):
    baseline = execute("baseline_normal")
    faulted = execute(f"chws_sensor_{kind}")
    assert [s.sample for s in faulted.scans] == [s.sample for s in baseline.scans]
    assert [s.temperatures["plant.chwr.temperature"] for s in faulted.scans] == [
        s.temperatures["plant.chwr.temperature"] for s in baseline.scans
    ]
    assert any(
        a.temperatures != b.temperatures for a, b in zip(baseline.scans, faulted.scans, strict=True)
    )
    assert faulted.scans[-1].temperatures == baseline.scans[-1].temperatures


def test_seeded_noise_and_run_identity():
    first = execute("chws_sensor_noise", 7)
    repeat = execute("chws_sensor_noise", 7)
    different = execute("chws_sensor_noise", 8)
    assert len({first.run_id, repeat.run_id, different.run_id}) == 3
    assert first.scans == repeat.scans
    assert [s.sample for s in first.scans] == [s.sample for s in different.scans]
    assert [s.temperatures for s in first.scans] != [s.temperatures for s in different.scans]


def test_combined_physics_are_conservative_with_shared_hydraulic_operating_point():
    scenario, data = load("hydraulic_restriction_trip")
    data["faults"] += [
        {
            "id": "pump",
            "type": "PUMP_DEGRADATION",
            "target": "P-101",
            "start": 410,
            "end": 435,
            "parameters": {"head_factor": 0.8},
        },
        {
            "id": "load",
            "type": "HIGH_THERMAL_LOAD",
            "target": "external_load",
            "start": 420,
            "end": 430,
            "parameters": {"added_load_w": 20_000},
        },
    ]
    combined = Experiment(Scenario.parse(data), 7)
    baseline = ChilledWaterPlant()
    expected_plant = ChilledWaterPlant(
        replace(
            baseline.config,
            pump=replace(baseline.config.pump, full_speed_shutoff_head_m=24),
            hydraulic_loop=replace(
                baseline.config.hydraulic_loop, system_resistance_s2_m5=1_750_000
            ),
        )
    )
    for index in range(scenario.config.steps):
        scan = combined.step().sample
        transition = scan.physical.transition
        command = transition.inputs.pump_command
        effective = expected_plant if 410 <= index < 435 else baseline
        assert transition.observations.pump == effective.operating_point(command)
        assert scenario.config.dt_s <= effective.maximum_timestep_s(
            transition.observations.pump.water_flow_kg_s
        )
        before, after = transition.previous_state, transition.next_state
        if index:
            assert before == combined.scans[-2].sample.physical.transition.next_state
        for temperature in (after.supply_temperature_k, after.return_temperature_k):
            assert math.isfinite(temperature) and temperature > 0
        cooling = transition.observations.chiller.cooling_power_w
        load_w = transition.inputs.heat_load_w
        assert load_w == (320_000 if 420 <= index < 430 else 300_000)
        assert 0 <= cooling <= effective.config.chiller.rated_cooling_power_w
        delta_j = effective.config.water_specific_heat_j_per_kg_k * (
            effective.config.supply_thermal_mass_kg
            * (after.supply_temperature_k - before.supply_temperature_k)
            + effective.config.return_thermal_mass_kg
            * (after.return_temperature_k - before.return_temperature_k)
        )
        assert delta_j == pytest.approx((load_w - cooling) * scenario.config.dt_s, abs=1e-6)
    combined.finish()
    assert combined.sim.plant.config == baseline.config
    assert combined.scans[410].sample.control.inputs.pump_command == PumpCommand(0.8)
    assert not combined.scans[410].sample.control.permissives.minimum_flow
    assert combined.scans[410].sample.control.interlocks.loss_of_flow
    assert combined.scans[410].sample.control.inputs.chiller_command.value == 0
    assert combined.scans[436].sample.control.permissives.minimum_flow
    assert combined.scans[436].sample.control.state.chiller.state.value == "FAULTED"


def test_off_grid_interval_and_scan_boundary_order():
    _, data = load("chws_sensor_dropout")
    data["steps"] = 8
    data["dt_s"] = 0.25
    data["faults"] = [
        {
            "id": "dropout",
            "type": "SENSOR_DROPOUT",
            "target": "plant.chwr.temperature",
            "start": 0.15,
            "end": 0.75,
        },
        {
            "id": "freeze",
            "type": "SENSOR_FREEZE",
            "target": "plant.chwr.temperature",
            "start": 0.75,
            "end": 1.25,
        },
    ]
    experiment = Experiment(Scenario.parse(data), 1)
    for _ in range(8):
        experiment.step()
    experiment.finish()
    events = [e for e in experiment.events if e.event_type != EventType.SCHEDULED]
    assert [(e.fault_id, e.event_type, e.actual_simulation_time_s) for e in events] == [
        ("dropout", EventType.ACTIVE, 0.25),
        ("dropout", EventType.CLEARED, 0.75),
        ("freeze", EventType.ACTIVE, 0.75),
        ("freeze", EventType.CLEARED, 1.25),
    ]
    tag = "plant.chwr.temperature"
    assert [s.temperatures[tag].quality for s in experiment.scans[:4]] == [
        Quality.GOOD,
        Quality.UNAVAILABLE,
        Quality.UNAVAILABLE,
        Quality.GOOD,
    ]
    assert (
        experiment.scans[3].temperatures[tag].value == experiment.scans[0].temperatures[tag].value
    )
    assert (
        experiment.scans[5].temperatures[tag].value != experiment.scans[0].temperatures[tag].value
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("target", "chiller.ch01.command"),
        ("start", -1),
        ("end", 400),
        ("end", 999),
        ("parameters", {"offset_c": float("nan")}),
        ("parameters", {"offset_c": True}),
        ("parameters", {"offset_c": 2, "actuator": "pump"}),
        ("seed", 42),
    ],
)
def test_invalid_scenario_input_is_rejected(field, value):
    _, data = load("chws_sensor_bias")
    data["faults"][1][field] = value
    with pytest.raises(ValueError):
        Scenario.parse(data)


def test_overlapping_sensor_injections_on_one_instrument_are_rejected():
    _, data = load("chws_sensor_bias")
    data["faults"].append(dict(data["faults"][1], id="another"))
    with pytest.raises(ValueError, match="overlapping"):
        Scenario.parse(data)


def test_no_writable_physical_target_and_no_sensor_state_leak():
    experiment = execute("chws_sensor_dropout")
    for name in ("plant.chws.temperature", "pump.p101.command", "chiller.ch01.command"):
        with pytest.raises(PermissionError):
            experiment.runtime.write({name: 42.0})
    clean = Experiment(load("baseline_normal")[0], 42)
    assert clean.step().temperatures["plant.chws.temperature"].quality == Quality.GOOD


def test_cli_persists_distinct_runs_and_empty_network_trace(tmp_path):
    for _ in range(2):
        assert run("hydraulic_restriction_trip", 42, tmp_path) == 0
    first, second = (tmp_path / "hydraulic_restriction_trip").iterdir()
    assert (first / "physical_trace.jsonl").read_bytes() == (
        second / "physical_trace.jsonl"
    ).read_bytes()
    assert json.loads((first / "manifest.json").read_text())["status"] == "PASS"
    assert first.name != second.name
    assert (first / "observed_trace.jsonl").read_bytes() == b""


def test_cli_reports_failed_observed_outcome(tmp_path):
    _, data = load("hydraulic_restriction_trip")
    data["faults"][1]["parameters"]["resistance_factor"] = 1.1
    file = tmp_path / "fail.json"
    file.write_text(json.dumps(data))
    assert run(str(file), 42, tmp_path) == 1
    (manifest,) = (tmp_path / data["id"]).glob("*/manifest.json")
    assert json.loads(manifest.read_text())["status"] == "FAIL"
