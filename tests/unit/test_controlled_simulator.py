import subprocess
import sys
from dataclasses import replace
from itertools import pairwise

import pytest

from packages.control.equipment import EquipmentState as ES
from packages.control.models import ControlMode, PlantControllerConfig, PlantControlRequest
from packages.control.pid import PIDConfig
from packages.domain import ChillerCommand, FixedStepClock, PumpCommand
from services.simulator.controlled import (
    ControlChange,
    controls_acceptance_schedule,
    run_controlled_simulation,
)
from services.simulator.runner import SimulationConfig


def test_complete_acceptance_sequence_closed_loop_interlock_reset_and_shutdown() -> None:
    samples = run_controlled_simulation()
    assert samples == run_controlled_simulation()
    assert len(samples) == 1230
    assert all(s.control.plant_state == "OFF" for s in samples[:10])
    assert samples[10].control.state.pump.state == ES.STARTING
    assert samples[13].control.state.pump.state == ES.RUNNING
    assert samples[13].control.state.chiller.state == ES.STARTING
    assert samples[18].control.state.chiller.state == ES.RUNNING
    assert samples[18].control.chiller_owner == "AUTO"
    before, disturbed, settled = (samples[i - 1] for i in (400, 480, 800))
    assert abs(before.physical.transition.next_state.supply_temperature_k - 280.15) < 0.05
    assert (
        disturbed.physical.transition.next_state.return_temperature_k
        > before.physical.transition.next_state.return_temperature_k
    )
    assert (
        disturbed.physical.transition.next_state.supply_temperature_k
        > before.physical.transition.next_state.supply_temperature_k
    )
    assert disturbed.control.pid.output > before.control.pid.output
    assert abs(settled.physical.transition.next_state.supply_temperature_k - 280.15) < 0.05
    trip = samples[800]
    assert trip.control.interlocks.loss_of_flow
    assert trip.control.chiller_owner == "INTERLOCK"
    assert trip.control.inputs.chiller_command.value == 0
    assert trip.physical.transition.observations.chiller.cooling_power_w == 0
    assert trip.physical.transition.observations.pump.water_flow_kg_s == 0
    assert {a.identity for a in trip.control.alarms if a.active} == {
        "LOSS_OF_FLOW",
        "CHILLER_TRIPPED",
    }
    assert all(s.control.state.chiller.state == ES.FAULTED for s in samples[800:810])
    assert samples[810].control.state.chiller.state == ES.OFF
    assert samples[820].control.state.pump.state == ES.STARTING
    assert samples[828].control.state.chiller.state == ES.RUNNING
    assert abs(samples[1199].physical.transition.next_state.supply_temperature_k - 280.15) < 0.05
    stop = samples[1200]
    assert stop.control.state.chiller.state == ES.STOPPING
    assert stop.control.state.pump.state == ES.RUNNING
    assert stop.control.inputs.chiller_command.value == 0
    assert samples[1203].control.state.chiller.state == ES.OFF
    assert samples[1204].control.state.pump.state == ES.STOPPING
    assert samples[1209].control.plant_state == "OFF"
    assert samples[-1].control.inputs.pump_command.value == 0
    assert samples[-1].control.inputs.chiller_command.value == 0
    for a, b in pairwise(samples):
        assert a.physical.end_time_s == b.physical.start_time_s
        assert b.physical.transition.previous_state is a.physical.transition.next_state
    for s in samples:
        if s.control.inputs.chiller_command.value > 0:
            assert s.control.permissives.all_satisfied
            assert s.control.state.chiller.state == ES.RUNNING
            assert s.physical.transition.observations.pump.water_flow_kg_s >= 5


@pytest.mark.parametrize("mode", list(ControlMode))
@pytest.mark.parametrize("speed", [0, 0.1, 0.249])
def test_start_prevented_without_minimum_flow_in_any_mode(mode: ControlMode, speed: float) -> None:
    request = PlantControlRequest(run=True, mode=mode, manual_pump=PumpCommand(speed))
    samples = run_controlled_simulation(
        SimulationConfig(steps=30),
        controller_config=PlantControllerConfig(auto_pump=PumpCommand(speed)),
        schedule=(ControlChange(0, request, 300000),),
    )
    assert all(s.control.inputs.chiller_command.value == 0 for s in samples)
    assert all(s.control.state.chiller.state == ES.OFF for s in samples)
    assert all(not s.control.permissives.minimum_flow for s in samples)


def test_manual_command_safety_ownership_auto_transfer_and_setpoint_change() -> None:
    manual = PlantControlRequest(
        run=True, mode=ControlMode.MANUAL, manual_chiller=ChillerCommand(0.65)
    )
    changes = (
        ControlChange(0, manual, 300000),
        ControlChange(30, replace(manual, mode=ControlMode.AUTO, setpoint_k=281.15), 300000),
    )
    samples = run_controlled_simulation(SimulationConfig(steps=32), schedule=changes)
    assert samples[29].control.inputs.chiller_command.value == 0.65
    assert samples[30].control.inputs.chiller_command.value == pytest.approx(0.65)
    assert samples[30].control.pid.tracking
    assert not samples[31].control.pid.tracking
    assert samples[31].control.inputs.chiller_command.value == samples[31].control.pid.output


def test_temperature_alarms_are_advisory_and_do_not_remove_authority() -> None:
    config = SimulationConfig(
        steps=50, initial_supply_temperature_k=289.15, initial_return_temperature_k=295.15
    )
    request = PlantControlRequest(run=True, mode=ControlMode.MANUAL)
    samples = run_controlled_simulation(config, schedule=(ControlChange(0, request, 300000),))
    alarm = samples[20].control
    assert alarm.state.high_alarm.active
    assert alarm.inputs.chiller_command.value == 0.6
    assert alarm.permissives.all_satisfied and not alarm.interlocks.tripped


def test_sample_semantics_clock_origin_and_off_grid_change() -> None:
    cfg = SimulationConfig(steps=4, dt_s=0.5)
    samples = run_controlled_simulation(
        cfg,
        clock=FixedStepClock(0.5, 100),
        schedule=(
            ControlChange(0, PlantControlRequest(), 300000),
            ControlChange(0.75, PlantControlRequest(run=True), 400000),
        ),
    )
    assert [s.physical.start_time_s for s in samples] == [100, 100.5, 101, 101.5]
    assert [s.control.request.run for s in samples] == [False, False, True, True]
    assert all(
        s.control.pid.process_variable == s.physical.transition.previous_state.supply_temperature_k
        for s in samples
    )


@pytest.mark.parametrize("dt", [0.25, 0.5, 2])
def test_equivalent_control_sample_periods_preserve_safety_and_recovery(dt: float) -> None:
    samples = run_controlled_simulation(SimulationConfig(steps=round(1230 / dt), dt_s=dt))
    assert (
        abs(
            samples[round(800 / dt) - 1].physical.transition.next_state.supply_temperature_k
            - 280.15
        )
        < 0.05
    )
    assert samples[round(800 / dt)].control.inputs.chiller_command.value == 0
    assert samples[round(800 / dt)].control.interlocks.loss_of_flow
    assert samples[-1].control.plant_state == "OFF"


def test_invalid_schedules_sample_times_clocks_and_physics_steps() -> None:
    first = controls_acceptance_schedule()[0]
    for schedule in ((), (replace(first, start_s=1),), (first, first)):
        with pytest.raises(ValueError):
            run_controlled_simulation(schedule=schedule)
    with pytest.raises(ValueError, match="sample time"):
        run_controlled_simulation(
            controller_config=PlantControllerConfig(pid=PIDConfig(sample_time_s=2))
        )
    with pytest.raises(ValueError, match="exactly match"):
        run_controlled_simulation(clock=FixedStepClock(2))
    with pytest.raises(ValueError, match="mixing limit"):
        run_controlled_simulation(SimulationConfig(steps=2, dt_s=100))


@pytest.mark.parametrize("dt", [1, 0.5])
def test_cli_controls_default_runs_complete_scenario_and_rejects_conflict(dt: float) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "services.simulator",
            "--scenario",
            "controls",
            "--dt-s",
            str(dt),
            "--print-every",
            "200",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "PV_c PID pump_u chiller_u" in result.stdout
    assert "LOSS_OF_FLOW,CHILLER_TRIPPED" in result.stdout
    assert result.stdout.splitlines()[-1].split()[:4] == ["1230.0", "OFF", "OFF", "OFF"]
    bad = subprocess.run(
        [
            sys.executable,
            "-m",
            "services.simulator",
            "--scenario",
            "controls",
            "--demo-proportional",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 2 and "Traceback" not in bad.stderr
