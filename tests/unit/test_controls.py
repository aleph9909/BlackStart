from dataclasses import replace

import pytest

from packages.control.alarms import AlarmState, temperature_alarm, update_alarm
from packages.control.equipment import EquipmentState as ES
from packages.control.equipment import EquipmentStatus, advance_equipment
from packages.control.models import (
    ControlMode,
    PlantControllerConfig,
    PlantControlRequest,
    PlantControlState,
)
from packages.control.plant_controller import PlantController
from packages.domain import PlantState, PumpCommand, PumpObservation
from packages.physics import ChilledWaterPlant


def advance(s: EquipmentStatus, **kwargs: object) -> EquipmentStatus:
    args = dict(
        run=True, permitted=True, trip=False, reset=False, start_delay_s=3, stop_delay_s=2, dt_s=1
    )
    args.update(kwargs)
    return advance_equipment(s, **args)


def test_equipment_legal_transitions_delays_and_restart_during_shutdown() -> None:
    s = advance(EquipmentStatus())
    assert s.state == ES.STARTING
    for _ in range(2):
        s = advance(s)
        assert s.state == ES.STARTING
    s = advance(s)
    assert s.state == ES.RUNNING
    s = advance(s, run=False)
    assert s.state == ES.STOPPING
    s = advance(s)
    assert s.state == ES.STOPPING
    s = advance(s)
    assert s.state == ES.OFF
    assert advance(s).state == ES.STARTING


@pytest.mark.parametrize("old", list(ES))
def test_trip_dominates_start_and_reset_from_every_state(old: ES) -> None:
    s = advance(EquipmentStatus(old), trip=True, reset=True)
    assert s.state == ES.FAULTED
    assert advance(s, reset=True).state == ES.FAULTED  # Run still requested.
    assert advance(s, reset=True, run=False).state == ES.OFF


def test_permissive_and_zero_delay_cannot_skip_starting() -> None:
    assert advance(EquipmentStatus(), permitted=False).state == ES.OFF
    s = advance(EquipmentStatus(), start_delay_s=0)
    assert s.state == ES.STARTING
    assert advance(s, permitted=False).state == ES.STOPPING


def test_alarm_delay_hysteresis_pending_clear_and_chatter() -> None:
    state = AlarmState("HIGH")

    def scan(pv: float) -> AlarmState:
        nonlocal state
        state = temperature_alarm(
            state, pv, threshold_k=285, hysteresis_k=0.5, high=True, delay_s=3, dt_s=1
        )
        return state

    assert not scan(286).active
    assert not scan(284.8).active  # Condition holds within hysteresis during debounce.
    assert scan(286).active
    assert scan(284.8).active
    assert not scan(284.5).active
    assert scan(285).pending_s == 0
    assert not scan(286).active
    assert not scan(284).active
    assert not scan(286).active
    low = temperature_alarm(
        AlarmState("LOW"), 276, threshold_k=278, hysteresis_k=0.5, high=False, delay_s=0, dt_s=1
    )
    assert low.active
    assert not temperature_alarm(
        low, 278.5, threshold_k=278, hysteresis_k=0.5, high=False, delay_s=0, dt_s=1
    ).active
    assert not update_alarm(AlarmState("TRIP", True, True), False, 0, 1).active


def controller() -> PlantController:
    plant = ChilledWaterPlant()
    return PlantController(
        lambda command: plant.pump.operating_point(command, plant.config.hydraulic_loop)
    )


@pytest.mark.parametrize("mode", list(ControlMode))
@pytest.mark.parametrize(
    "pump_state,previous_flow,manual_speed",
    [
        (ES.OFF, 16, 0.8),
        (ES.STARTING, 16, 0.8),
        (ES.RUNNING, 0, 0.8),
        (ES.RUNNING, 16, 0),
    ],
)
def test_no_path_energizes_chiller_without_pump_and_flow(
    mode: ControlMode,
    pump_state: ES,
    previous_flow: float,
    manual_speed: float,
) -> None:
    c = controller()
    if mode == ControlMode.AUTO and manual_speed == 0:
        c = PlantController(c.flow_for_command, PlantControllerConfig(auto_pump=PumpCommand(0)))
    s = PlantControlState(pump=EquipmentStatus(pump_state), chiller=EquipmentStatus(ES.RUNNING))
    r = PlantControlRequest(run=True, mode=mode, manual_pump=PumpCommand(manual_speed))
    out = c.step(
        s,
        r,
        PlantState(282.15, 286.15),
        PumpObservation(water_flow_kg_s=previous_flow),
        heat_load_w=300000,
        dt_s=1,
    )
    assert out.inputs.chiller_command.value == 0
    assert not out.permissives.all_satisfied
    assert out.state.chiller.state == ES.FAULTED


def test_trip_latch_reset_and_manual_auto_bumpless_transfer() -> None:
    c = controller()
    s = PlantControlState(pump=EquipmentStatus(ES.RUNNING), chiller=EquipmentStatus(ES.RUNNING))
    physical, flow = PlantState(282.15, 286.15), PumpObservation(water_flow_kg_s=16)
    manual = PlantControlRequest(run=True, mode=ControlMode.MANUAL)
    out = c.step(s, manual, physical, flow, heat_load_w=300000, dt_s=1)
    assert out.inputs.chiller_command.value == 0.6 and out.chiller_owner == "MANUAL"
    auto = c.step(
        out.state,
        replace(manual, mode=ControlMode.AUTO),
        physical,
        flow,
        heat_load_w=300000,
        dt_s=1,
    )
    assert auto.inputs.chiller_command.value == pytest.approx(0.6)
    assert auto.chiller_owner == "AUTO"
    trip = c.step(
        auto.state,
        replace(manual, manual_pump=PumpCommand(0)),
        physical,
        flow,
        heat_load_w=300000,
        dt_s=1,
    )
    assert trip.interlocks.loss_of_flow and trip.inputs.chiller_command.value == 0
    latched = c.step(
        trip.state, replace(manual, reset=True), physical, flow, heat_load_w=300000, dt_s=1
    )
    assert latched.state.chiller.state == ES.FAULTED
    reset = c.step(
        latched.state,
        replace(manual, run=False, reset=True),
        physical,
        flow,
        heat_load_w=300000,
        dt_s=1,
    )
    assert reset.state.chiller.state == ES.OFF
    assert reset.inputs.chiller_command.value == 0


def test_invalid_control_configs_and_requests() -> None:
    for kwargs in ({"minimum_flow_kg_s": 0}, {"pump_start_s": -1}, {"low_temperature_k": 300}):
        with pytest.raises(ValueError):
            PlantControllerConfig(**kwargs)
    with pytest.raises(TypeError):
        PlantControlRequest(mode="MANUAL")
    with pytest.raises(ValueError):
        PlantControlRequest(setpoint_k=0)
