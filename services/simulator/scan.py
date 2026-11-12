"""Authoritative synchronous scan, independent of transport and wall time."""

import math
from dataclasses import dataclass

from packages.control import PlantController, PlantControllerConfig, PlantControlState
from packages.control.pid import PIDConfig
from packages.domain import (
    FixedStepClock,
    PlantState,
    PumpCommand,
    PumpObservation,
    SimulationSample,
)
from packages.physics import ChilledWaterPlant, PlantConfig
from packages.protocols.runtime import PendingRequestState, ProtocolRuntime
from services.simulator.controlled import ControlledSample
from services.simulator.runner import SimulationConfig


@dataclass(frozen=True)
class ScanState:
    """State after canonical publication and before the next request consumption."""

    time_s: float
    completed_scans: int
    simulation: SimulationConfig
    plant: PlantConfig
    physical: PlantState
    control: PlantControlState
    controller: PlantControllerConfig
    previous_flow: PumpObservation
    pending: PendingRequestState

    def __post_init__(self) -> None:
        dt = self.simulation.dt_s
        if dt != self.controller.pid.sample_time_s:
            raise ValueError("controller sample time must equal simulation timestep")
        nominal_time = self.completed_scans * dt
        if (
            self.completed_scans < 0
            or not math.isfinite(self.time_s)
            or self.time_s < 0
            or not math.isclose(self.time_s, nominal_time, rel_tol=1e-9)
            or self.time_s + dt <= self.time_s
            or self.pending.boundary_s != self.time_s
        ):
            raise ValueError("checkpoint clock and scan boundary disagree")
        for alarm, identity in zip(
            (
                self.control.high_alarm,
                self.control.low_alarm,
                self.control.flow_alarm,
                self.control.trip_alarm,
            ),
            ("CHWS_HIGH", "CHWS_LOW", "LOSS_OF_FLOW", "CHILLER_TRIPPED"),
            strict=True,
        ):
            if (
                alarm.identity != identity
                or not math.isfinite(alarm.pending_s)
                or alarm.pending_s < 0
                or (alarm.active and not alarm.condition)
                or (not alarm.condition and alarm.pending_s != 0)
            ):
                raise ValueError("invalid alarm checkpoint state")
        pv = self.control.pid.previous_pv
        if pv is not None and pv <= 0:
            raise ValueError("invalid PID previous process temperature")
        validate_timestep(ChilledWaterPlant(self.plant), dt)


def validate_timestep(plant: ChilledWaterPlant, dt_s: float) -> None:
    # Any future valid manual request and the shutdown fallback must be safe.
    full_flow = plant.operating_point(PumpCommand(1))
    if dt_s > plant.maximum_timestep_s(full_flow.water_flow_kg_s):
        raise ValueError("dt_s exceeds full-speed passive mixing limit")


class ControlledScan:
    """One scan at a time, the identical Phase 2 request -> control -> physics path."""

    def __init__(
        self,
        runtime: ProtocolRuntime,
        config: SimulationConfig | None = None,
        *,
        state: ScanState | None = None,
    ) -> None:
        self.runtime = runtime
        if state is None:
            self.config = config or SimulationConfig()
            self.plant = ChilledWaterPlant()
            validate_timestep(self.plant, self.config.dt_s)
            self.clock = FixedStepClock(self.config.dt_s)
            self.physical = PlantState(
                self.config.initial_supply_temperature_k,
                self.config.initial_return_temperature_k,
            )
            self.control_state = PlantControlState()
            self.previous_flow = PumpObservation()
            self.completed_scans = 0
            control_config = PlantControllerConfig(pid=PIDConfig(sample_time_s=self.config.dt_s))
        else:
            if config is not None or runtime.export_pending() != state.pending:
                raise ValueError(
                    "restoration requires the captured configuration and pending intent"
                )
            self.config = state.simulation
            self.plant = ChilledWaterPlant(state.plant)
            self.clock = FixedStepClock(self.config.dt_s, state.time_s)
            self.physical = state.physical
            self.control_state = state.control
            self.previous_flow = state.previous_flow
            self.completed_scans = state.completed_scans
            control_config = state.controller
        self.controller = PlantController(
            lambda command: self.plant.operating_point(command), control_config
        )

    def export_state(self) -> ScanState:
        """Called by the scan owner between synchronous scans, including boundary zero."""
        return ScanState(
            self.clock.now_s,
            self.completed_scans,
            self.config,
            self.plant.config,
            self.physical,
            self.control_state,
            self.controller.config,
            self.previous_flow,
            self.runtime.export_pending(),
        )

    def step(self, *, heat_load_w: float | None = None) -> ControlledSample:
        # No await between request capture, control, physics and snapshot publication.
        output = self.controller.step(
            self.control_state,
            self.runtime.take_request(),
            self.physical,
            self.previous_flow,
            heat_load_w=self.config.heat_load_w if heat_load_w is None else heat_load_w,
            dt_s=self.config.dt_s,
        )
        start = self.clock.now_s
        transition = self.plant.step(self.physical, output.inputs, self.clock.step_s)
        physical = SimulationSample(start, self.clock.advance(), transition)
        self.physical = transition.next_state
        self.previous_flow = transition.observations.pump
        self.control_state = output.state
        self.runtime.publish(physical, output)
        self.completed_scans += 1
        return ControlledSample(physical, output)
