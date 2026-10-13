import math

import pytest

from packages.control import BoundedProportionalController
from packages.domain import ChillerCommand, FixedStepClock, PlantInputs, PumpCommand
from services.simulator import InputChange, SimulationConfig, run_simulation
from services.simulator.scenarios import acceptance_schedule


def test_identical_initial_state_configuration_and_input_sequence_are_deterministic() -> None:
    config = SimulationConfig(steps=960, dt_s=0.25)
    first = run_simulation(config, input_schedule=acceptance_schedule())
    second = run_simulation(config, input_schedule=acceptance_schedule())
    assert first == second
    assert first[-1].sim_time_s == 240


def test_simulation_exposes_required_phase_one_signals() -> None:
    final = run_simulation(SimulationConfig(steps=5))[-1]
    assert final.sim_time_s == 5
    assert final.inputs.heat_load_w == 300_000
    assert final.inputs.pump_command.value == 0.8
    assert final.inputs.chiller_command.value == 0.6
    assert final.state.pump.water_flow_kg_s == pytest.approx(16)
    assert final.state.pump.head_m > 0
    assert math.isfinite(final.state.supply_temperature_k)
    assert math.isfinite(final.state.return_temperature_k)
    assert final.state.chiller.cooling_power_w == 300_000


def test_acceptance_scenario_changes_one_input_at_a_time_with_coherent_response() -> None:
    samples = run_simulation(input_schedule=acceptance_schedule())
    baseline, load_start, load_end, cooling_start, cooling_end, pump_start = (
        samples[i] for i in (59, 60, 119, 120, 179, 180)
    )
    assert load_start.inputs.pump_command == baseline.inputs.pump_command
    assert load_start.inputs.chiller_command == baseline.inputs.chiller_command
    assert load_end.state.return_temperature_k > baseline.state.return_temperature_k
    assert cooling_start.inputs.pump_command == load_end.inputs.pump_command
    assert cooling_start.inputs.heat_load_w == load_end.inputs.heat_load_w
    assert cooling_start.state.supply_temperature_k < load_end.state.supply_temperature_k
    assert cooling_end.state.supply_temperature_k < load_end.state.supply_temperature_k
    assert pump_start.inputs.chiller_command == cooling_end.inputs.chiller_command
    assert pump_start.inputs.heat_load_w == cooling_end.inputs.heat_load_w
    assert cooling_end.state.pump.water_flow_kg_s == pytest.approx(16)
    assert pump_start.state.pump.water_flow_kg_s == pytest.approx(20)


def test_retained_proportional_demo_only_changes_chiller_command() -> None:
    config = SimulationConfig(steps=20, pump_command=PumpCommand(0.4))
    samples = run_simulation(config, controller=BoundedProportionalController())
    assert all(s.inputs.pump_command == config.pump_command for s in samples)
    assert len({s.inputs.chiller_command for s in samples}) > 1


def test_schedule_uses_elapsed_time_and_applies_changes_at_next_step_boundary() -> None:
    low = PlantInputs(300_000, PumpCommand(0.8), ChillerCommand(0.6))
    high = PlantInputs(400_000, PumpCommand(0.8), ChillerCommand(0.6))
    samples = run_simulation(
        SimulationConfig(steps=3),
        clock=FixedStepClock(start_s=100),
        input_schedule=(InputChange(0, low), InputChange(0.5, high)),
    )
    assert [s.inputs for s in samples] == [low, high, high]
    assert [s.sim_time_s for s in samples] == [101, 102, 103]


def test_invalid_schedule_clock_and_controller_combinations_are_rejected() -> None:
    inputs = acceptance_schedule()[0].inputs
    for schedule in (
        (),
        (InputChange(1, inputs),),
        (InputChange(0, inputs), InputChange(0, inputs)),
    ):
        with pytest.raises(ValueError):
            run_simulation(input_schedule=schedule)
    with pytest.raises(ValueError, match="mutually exclusive"):
        run_simulation(
            input_schedule=acceptance_schedule(), controller=BoundedProportionalController()
        )
    with pytest.raises(ValueError, match="exactly match"):
        run_simulation(clock=FixedStepClock(step_s=0.5))
