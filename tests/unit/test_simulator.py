import math

import pytest

from packages.control import BoundedProportionalController
from packages.domain import ChillerCommand, FixedStepClock, PlantInputs, PlantState, PumpCommand
from services.simulator import InputChange, SimulationConfig, run_simulation
from services.simulator.scenarios import acceptance_schedule


def test_identical_initial_state_configuration_and_input_sequence_are_deterministic() -> None:
    config = SimulationConfig(steps=960, dt_s=0.25)
    first = run_simulation(config, input_schedule=acceptance_schedule())
    second = run_simulation(config, input_schedule=acceptance_schedule())
    assert first == second
    assert first[-1].end_time_s == 240


def test_simulation_exposes_required_phase_one_signals() -> None:
    final = run_simulation(SimulationConfig(steps=5))[-1]
    assert final.end_time_s == 5
    assert final.transition.inputs.heat_load_w == 300_000
    assert final.transition.inputs.pump_command.value == 0.8
    assert final.transition.inputs.chiller_command.value == 0.6
    assert final.transition.observations.pump.water_flow_kg_s == pytest.approx(16)
    assert final.transition.observations.pump.head_m > 0
    assert math.isfinite(final.transition.next_state.supply_temperature_k)
    assert math.isfinite(final.transition.next_state.return_temperature_k)
    assert final.transition.observations.chiller.cooling_power_w == 300_000


def test_acceptance_scenario_changes_one_input_at_a_time_with_coherent_response() -> None:
    samples = run_simulation(input_schedule=acceptance_schedule())
    baseline, load_start, load_end, cooling_start, cooling_end, pump_start = (
        samples[i] for i in (59, 60, 119, 120, 179, 180)
    )
    assert load_start.transition.inputs.pump_command == baseline.transition.inputs.pump_command
    assert (
        load_start.transition.inputs.chiller_command == baseline.transition.inputs.chiller_command
    )
    assert (
        load_end.transition.next_state.return_temperature_k
        > baseline.transition.next_state.return_temperature_k
    )
    assert cooling_start.transition.inputs.pump_command == load_end.transition.inputs.pump_command
    assert cooling_start.transition.inputs.heat_load_w == load_end.transition.inputs.heat_load_w
    assert (
        cooling_start.transition.next_state.supply_temperature_k
        < load_end.transition.next_state.supply_temperature_k
    )
    assert (
        cooling_end.transition.next_state.supply_temperature_k
        < load_end.transition.next_state.supply_temperature_k
    )
    assert (
        pump_start.transition.inputs.chiller_command
        == cooling_end.transition.inputs.chiller_command
    )
    assert pump_start.transition.inputs.heat_load_w == cooling_end.transition.inputs.heat_load_w
    assert cooling_end.transition.observations.pump.water_flow_kg_s == pytest.approx(16)
    assert pump_start.transition.observations.pump.water_flow_kg_s == pytest.approx(20)


def test_retained_proportional_demo_only_changes_chiller_command() -> None:
    config = SimulationConfig(steps=20, pump_command=PumpCommand(0.4))
    samples = run_simulation(config, controller=BoundedProportionalController())
    assert all(s.transition.inputs.pump_command == config.pump_command for s in samples)
    assert len({s.transition.inputs.chiller_command for s in samples}) > 1


def test_schedule_uses_elapsed_time_and_applies_changes_at_next_step_boundary() -> None:
    low = PlantInputs(300_000, PumpCommand(0.8), ChillerCommand(0.6))
    high = PlantInputs(400_000, PumpCommand(0.8), ChillerCommand(0.6))
    samples = run_simulation(
        SimulationConfig(steps=3),
        clock=FixedStepClock(start_s=100),
        input_schedule=(InputChange(0, low), InputChange(0.5, high)),
    )
    assert [s.transition.inputs for s in samples] == [low, high, high]
    assert [s.start_time_s for s in samples] == [100, 101, 102]
    assert [s.end_time_s for s in samples] == [101, 102, 103]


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


def test_sample_interval_boundaries_and_state_continuity_are_explicit() -> None:
    samples = run_simulation(SimulationConfig(steps=2, dt_s=1))
    first, second = samples
    assert (first.start_time_s, first.end_time_s) == (0, 1)
    assert (second.start_time_s, second.end_time_s) == (1, 2)
    assert first.transition.previous_state == PlantState(282.15, 286.15)
    assert second.transition.previous_state is first.transition.next_state
    assert first.transition.observations.chiller.leaving_temperature_k == pytest.approx(
        286.15 - 300_000 / (16 * 4_186)
    )


def test_scheduled_change_is_applied_to_the_interval_starting_at_the_change_time() -> None:
    samples = run_simulation(input_schedule=acceptance_schedule())
    before_change, after_change = samples[59], samples[60]
    assert (before_change.start_time_s, before_change.end_time_s) == (59, 60)
    assert (after_change.start_time_s, after_change.end_time_s) == (60, 61)
    assert before_change.transition.inputs.heat_load_w == 300_000
    assert after_change.transition.inputs.heat_load_w == 400_000
    assert after_change.transition.previous_state is before_change.transition.next_state
