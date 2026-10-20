"""Shutdown authority regressions: operator STOP is distinct from actual flow loss."""

from dataclasses import replace

import pytest

from packages.control.equipment import EquipmentState as ES
from packages.control.equipment import EquipmentStatus
from packages.control.models import (
    ControlMode,
    PlantControllerConfig,
    PlantControlRequest,
    PlantControlState,
)
from packages.control.plant_controller import PlantController
from packages.domain import FixedStepClock, PlantState, PumpCommand, PumpObservation
from packages.physics import ChilledWaterPlant
from services.simulator.controlled import ControlChange, run_controlled_simulation
from services.simulator.runner import SimulationConfig


def running_state(speed: float = 0.65) -> PlantControlState:
    return PlantControlState(
        pump=EquipmentStatus(ES.RUNNING),
        chiller=EquipmentStatus(ES.RUNNING),
        mode=ControlMode.MANUAL,
        last_pump_command=PumpCommand(speed),
    )


def controller() -> PlantController:
    plant = ChilledWaterPlant()
    return PlantController(
        lambda command: plant.pump.operating_point(command, plant.config.hydraulic_loop)
    )


@pytest.mark.parametrize(
    "mode,manual_speed",
    [
        (ControlMode.MANUAL, 0),
        (ControlMode.MANUAL, 0.1),
        (ControlMode.MANUAL, 1),
        (ControlMode.MANUAL, 0.65),
        (ControlMode.AUTO, 0),
    ],
)
def test_orderly_stop_holds_proven_pump_command_until_shutdown_finishes(
    mode: ControlMode,
    manual_speed: float,
) -> None:
    c, plant = controller(), ChilledWaterPlant()
    state, physical = running_state(), PlantState(282.15, 286.15)
    previous_flow = c.flow_for_command(state.last_pump_command)
    request = PlantControlRequest(run=False, mode=mode, manual_pump=PumpCommand(manual_speed))
    statuses = []
    for scan in range(12):
        output = c.step(state, request, physical, previous_flow, heat_load_w=300000, dt_s=1)
        if scan == 0:
            assert output.state.chiller.state == ES.STOPPING
            assert output.state.pump.state == ES.RUNNING
        assert not output.interlocks.loss_of_flow and not output.interlocks.pump_unavailable
        assert output.state.chiller.state != ES.FAULTED
        assert output.inputs.chiller_command.value == 0
        assert output.pump_owner == "SEQUENCE"
        assert not output.state.flow_alarm.active and not output.state.trip_alarm.active
        if output.state.pump.state != ES.OFF:
            assert output.inputs.pump_command.value == 0.65
            assert c.flow_for_command(output.inputs.pump_command).water_flow_kg_s >= 5
        else:
            assert output.inputs.pump_command.value == 0
        statuses.append((output.state.chiller.state, output.state.pump.state))
        transition = plant.step(physical, output.inputs, 1)
        physical, previous_flow, state = (
            transition.next_state,
            transition.observations.pump,
            output.state,
        )
    assert statuses[3] == (ES.OFF, ES.RUNNING)
    assert statuses[4] == (ES.OFF, ES.STOPPING)
    assert statuses[9] == (ES.OFF, ES.OFF)


@pytest.mark.parametrize("stored_speed", [0, 0.1, 0.249, 0.25])
def test_shutdown_revalidates_retained_command_and_uses_auto_fallback(stored_speed: float) -> None:
    c = controller()
    output = c.step(
        running_state(stored_speed),
        PlantControlRequest(run=False),
        PlantState(282.15, 286.15),
        PumpObservation(water_flow_kg_s=16),
        heat_load_w=300000,
        dt_s=1,
    )
    assert output.inputs.pump_command.value == (0.25 if stored_speed == 0.25 else 0.8)
    assert output.permissives.minimum_flow
    assert output.state.chiller.state == ES.STOPPING
    assert output.pump_owner == "SEQUENCE"


@pytest.mark.parametrize("loss_source", ["previous_flow", "current_flow", "pump_unavailable"])
def test_actual_loss_during_chiller_rundown_still_trips(loss_source: str) -> None:
    c = controller()
    physical = PlantState(282.15, 286.15)
    flow = c.flow_for_command(PumpCommand(0.65))
    stopping = c.step(
        running_state(), PlantControlRequest(run=False), physical, flow, heat_load_w=300000, dt_s=1
    ).state
    if loss_source == "previous_flow":
        flow = PumpObservation()
    elif loss_source == "current_flow":
        # The injected existing resolver no longer establishes circulation.
        c = PlantController(lambda command: PumpObservation())
    else:
        stopping = replace(stopping, pump=EquipmentStatus(ES.OFF))
    output = c.step(
        stopping,
        PlantControlRequest(run=False, mode=ControlMode.MANUAL, manual_pump=PumpCommand(0)),
        physical,
        flow,
        heat_load_w=300000,
        dt_s=1,
    )
    assert output.interlocks.tripped
    assert output.state.chiller.state == ES.FAULTED
    assert output.inputs.chiller_command.value == 0
    assert output.state.trip_alarm.active
    assert output.chiller_owner == "INTERLOCK"
    if loss_source != "pump_unavailable":
        assert output.interlocks.loss_of_flow and output.state.flow_alarm.active
    else:
        assert output.interlocks.pump_unavailable


def test_insufficient_fallback_cannot_grant_flow_proof_or_hide_a_trip() -> None:
    c = controller()
    c = PlantController(c.flow_for_command, PlantControllerConfig(auto_pump=PumpCommand(0.1)))
    output = c.step(
        running_state(0),
        PlantControlRequest(run=False),
        PlantState(282.15, 286.15),
        PumpObservation(water_flow_kg_s=16),
        heat_load_w=300000,
        dt_s=1,
    )
    assert output.inputs.pump_command.value == 0.1
    assert not output.permissives.minimum_flow
    assert output.interlocks.loss_of_flow
    assert output.state.chiller.state == ES.FAULTED


def test_restart_and_mode_changes_cannot_take_pump_authority_during_rundown() -> None:
    c = controller()
    physical, flow = PlantState(282.15, 286.15), c.flow_for_command(PumpCommand(0.65))
    output = c.step(
        running_state(), PlantControlRequest(run=False), physical, flow, heat_load_w=300000, dt_s=1
    )
    for _ in range(2):
        output = c.step(
            output.state,
            PlantControlRequest(run=True, mode=ControlMode.MANUAL, manual_pump=PumpCommand(0)),
            physical,
            flow,
            heat_load_w=300000,
            dt_s=1,
        )
        assert output.state.chiller.state == ES.STOPPING
        assert output.inputs.pump_command.value == 0.65
        assert output.pump_owner == "SEQUENCE"
        assert not output.interlocks.tripped


def test_manual_zero_pump_stop_demonstration_on_real_plant() -> None:
    manual = PlantControlRequest(run=True, mode=ControlMode.MANUAL, manual_pump=PumpCommand(0.65))
    samples = run_controlled_simulation(
        SimulationConfig(steps=45),
        schedule=(
            ControlChange(0, manual, 300000),
            ControlChange(30, replace(manual, run=False, manual_pump=PumpCommand(0)), 300000),
        ),
    )
    assert samples[29].control.state.chiller.state == ES.RUNNING
    assert samples[30].control.state.chiller.state == ES.STOPPING
    assert samples[30].physical.transition.observations.pump.water_flow_kg_s == pytest.approx(13)
    assert samples[30].control.pump_owner == "SEQUENCE"
    assert samples[-1].control.plant_state == "OFF"
    assert all(
        not s.control.state.flow_alarm.active and not s.control.state.trip_alarm.active
        for s in samples
    )


def test_manual_schedule_preflight_includes_auto_shutdown_fallback() -> None:
    clock = FixedStepClock(20)
    with pytest.raises(ValueError, match="mixing limit"):
        run_controlled_simulation(
            SimulationConfig(steps=2, dt_s=20),
            clock=clock,
            schedule=(
                ControlChange(
                    0,
                    PlantControlRequest(mode=ControlMode.MANUAL, manual_pump=PumpCommand(0)),
                    300000,
                ),
            ),
        )
    assert clock.now_s == 0
