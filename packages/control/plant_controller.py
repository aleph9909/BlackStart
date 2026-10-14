"""One path from intent through sequencing and hard safety to physical commands."""

from collections.abc import Callable

from packages.control.alarms import temperature_alarm, update_alarm
from packages.control.equipment import EquipmentState as ES
from packages.control.equipment import advance_equipment
from packages.control.models import (
    ChillerInterlocks,
    ChillerPermissives,
    ControlMode,
    PlantControllerConfig,
    PlantControlOutput,
    PlantControlRequest,
    PlantControlState,
)
from packages.control.pid import PIDController
from packages.domain import ChillerCommand, PlantInputs, PlantState, PumpCommand, PumpObservation
from packages.domain.models import require_non_negative


class PlantController:
    """Flow resolver uses the existing algebraic pump model, injected by orchestration.

    Previous interval flow proves startup. Resolved final pump command proves this
    interval's flow too, preventing a same-scan manual speed reduction safety gap.
    """

    def __init__(
        self,
        flow_for_command: Callable[[PumpCommand], PumpObservation],
        config: PlantControllerConfig | None = None,
    ) -> None:
        self.config = config or PlantControllerConfig()
        self.flow_for_command = flow_for_command
        self.pid = PIDController(self.config.pid)

    def step(
        self,
        state: PlantControlState,
        request: PlantControlRequest,
        physical: PlantState,
        previous_flow: PumpObservation,
        *,
        heat_load_w: float,
        dt_s: float,
    ) -> PlantControlOutput:
        cfg = self.config
        require_non_negative("heat_load_w", heat_load_w)
        if dt_s != cfg.pid.sample_time_s:
            raise ValueError("dt_s must exactly match PID sample_time_s")
        # Keep pump requested until the chiller has completed its shutdown.
        pump_run = request.run or state.chiller.state in (ES.STARTING, ES.RUNNING, ES.STOPPING)
        pump = advance_equipment(
            state.pump,
            run=pump_run,
            permitted=True,
            trip=False,
            reset=request.reset,
            start_delay_s=cfg.pump_start_s,
            stop_delay_s=cfg.pump_stop_s,
            dt_s=dt_s,
        )
        selected_pump = cfg.auto_pump if request.mode == ControlMode.AUTO else request.manual_pump
        sequence_owns_pump = (
            not request.run or state.chiller.state == ES.STOPPING or pump.state == ES.STOPPING
        )
        if sequence_owns_pump:
            # Hold actual circulation through chiller shutdown and pump rundown.
            # Revalidate against current hydraulics; a stored command is not proof.
            retained_flow = self.flow_for_command(state.last_pump_command)
            selected_pump = (
                state.last_pump_command
                if retained_flow.water_flow_kg_s >= cfg.minimum_flow_kg_s
                else cfg.auto_pump
            )
        pump_command = (
            selected_pump
            if pump.state in (ES.STARTING, ES.RUNNING, ES.STOPPING)
            else (PumpCommand(0))
        )
        current_flow = self.flow_for_command(pump_command)
        flow_proven = previous_flow.water_flow_kg_s >= cfg.minimum_flow_kg_s and (
            current_flow.water_flow_kg_s >= cfg.minimum_flow_kg_s
        )
        operating = state.chiller.state in (ES.STARTING, ES.RUNNING, ES.STOPPING)
        interlocks = ChillerInterlocks(
            loss_of_flow=operating and not flow_proven,
            pump_unavailable=operating and pump.state != ES.RUNNING,
        )
        permissives = ChillerPermissives(
            pump_running=pump.state == ES.RUNNING,
            minimum_flow=flow_proven,
            no_hard_trip=state.chiller.state != ES.FAULTED and not interlocks.tripped,
        )
        chiller = advance_equipment(
            state.chiller,
            run=request.run,
            permitted=permissives.all_satisfied,
            trip=interlocks.tripped,
            reset=request.reset,
            start_delay_s=cfg.chiller_start_s,
            stop_delay_s=cfg.chiller_stop_s,
            dt_s=dt_s,
        )
        authority = chiller.state == ES.RUNNING and request.run and permissives.all_satisfied
        pid_state = state.pid if state.chiller.state == ES.RUNNING else self.pid.reset()
        tracking: float | None = None
        owner = request.mode.value
        if not authority:
            tracking = 0.0
            owner = "INTERLOCK" if interlocks.tripped or chiller.state == ES.FAULTED else "SEQUENCE"
        elif request.mode == ControlMode.MANUAL:
            tracking = min(cfg.pid.output_max, request.manual_chiller.value)
        elif state.mode == ControlMode.MANUAL and state.chiller.state == ES.RUNNING:
            # First AUTO scan holds the last tracked manual command (bumpless transfer).
            tracking = min(cfg.pid.output_max, state.last_chiller_command.value)
        pid_state, pid = self.pid.step(
            pid_state,
            request.setpoint_k,
            physical.supply_temperature_k,
            dt_s=dt_s,
            track_output=tracking,
        )
        selected_chiller = (
            request.manual_chiller.value if request.mode == ControlMode.MANUAL else (pid.output)
        )
        # Final safety authority always wins; MANUAL is no bypass.
        chiller_command = ChillerCommand(selected_chiller if authority else 0.0)
        alarm_enabled = request.run or chiller.state == ES.FAULTED
        high = temperature_alarm(
            state.high_alarm,
            physical.supply_temperature_k,
            threshold_k=cfg.high_temperature_k,
            hysteresis_k=cfg.alarm_hysteresis_k,
            high=True,
            delay_s=cfg.temperature_alarm_delay_s,
            dt_s=dt_s,
            enabled=alarm_enabled,
        )
        low = temperature_alarm(
            state.low_alarm,
            physical.supply_temperature_k,
            threshold_k=cfg.low_temperature_k,
            hysteresis_k=cfg.alarm_hysteresis_k,
            high=False,
            delay_s=cfg.temperature_alarm_delay_s,
            dt_s=dt_s,
            enabled=alarm_enabled,
        )
        flow_condition = interlocks.loss_of_flow or (
            state.flow_alarm.condition and not flow_proven and chiller.state == ES.FAULTED
        )
        flow_alarm = update_alarm(state.flow_alarm, flow_condition, 0, dt_s)
        trip_alarm = update_alarm(state.trip_alarm, chiller.state == ES.FAULTED, 0, dt_s)
        next_state = PlantControlState(
            pump=pump,
            chiller=chiller,
            pid=pid_state,
            mode=request.mode,
            last_pump_command=pump_command,
            last_chiller_command=chiller_command,
            high_alarm=high,
            low_alarm=low,
            flow_alarm=flow_alarm,
            trip_alarm=trip_alarm,
        )
        return PlantControlOutput(
            next_state,
            request,
            PlantInputs(heat_load_w, pump_command, chiller_command),
            permissives,
            interlocks,
            pid,
            "SEQUENCE"
            if sequence_owns_pump or pump.state not in (ES.STARTING, ES.RUNNING, ES.STOPPING)
            else request.mode.value,
            owner,
            pump_run,
            request.run,
        )
