"""Deterministic Phase 2 orchestration; original direct-physics runner stays available."""

from dataclasses import dataclass, replace
from itertools import pairwise

from packages.control.models import (
    ControlMode,
    PlantControllerConfig,
    PlantControlOutput,
    PlantControlRequest,
    PlantControlState,
)
from packages.control.pid import PIDConfig
from packages.control.plant_controller import PlantController
from packages.domain import (
    FixedStepClock,
    PlantState,
    PumpCommand,
    PumpObservation,
    SimulationClock,
    SimulationSample,
)
from packages.domain.models import require_non_negative
from packages.physics import ChilledWaterPlant
from services.simulator.runner import SimulationConfig


@dataclass(frozen=True)
class ControlChange:
    start_s: float
    request: PlantControlRequest
    heat_load_w: float

    def __post_init__(self) -> None:
        require_non_negative("start_s", self.start_s)
        require_non_negative("heat_load_w", self.heat_load_w)


@dataclass(frozen=True)
class ControlledSample:
    physical: SimulationSample
    control: PlantControlOutput


def controls_acceptance_schedule() -> tuple[ControlChange, ...]:
    running = PlantControlRequest(run=True)
    stopped = PlantControlRequest()
    return (
        ControlChange(0, stopped, 300_000),
        ControlChange(10, running, 300_000),
        ControlChange(400, running, 400_000),
        # Legitimate operator command: deliberately remove circulation in MANUAL.
        ControlChange(
            800, replace(running, mode=ControlMode.MANUAL, manual_pump=PumpCommand(0)), 400_000
        ),
        # Reset requires STOP; restore pump ownership, then explicitly restart.
        ControlChange(810, replace(stopped, reset=True), 400_000),
        ControlChange(820, running, 400_000),
        ControlChange(1200, stopped, 400_000),
    )


def run_controlled_simulation(
    config: SimulationConfig | None = None,
    *,
    controller_config: PlantControllerConfig | None = None,
    plant: ChilledWaterPlant | None = None,
    clock: SimulationClock | None = None,
    schedule: tuple[ControlChange, ...] | None = None,
) -> tuple[ControlledSample, ...]:
    cfg = config or SimulationConfig(steps=1230)
    controls = controller_config or PlantControllerConfig(pid=PIDConfig(sample_time_s=cfg.dt_s))
    if controls.pid.sample_time_s != cfg.dt_s:
        raise ValueError("control sample time must exactly match simulation dt_s")
    simulation_clock = clock or FixedStepClock(cfg.dt_s)
    if simulation_clock.step_s != cfg.dt_s:
        raise ValueError("clock step_s must exactly match SimulationConfig.dt_s")
    changes = schedule if schedule is not None else controls_acceptance_schedule()
    if not changes or changes[0].start_s != 0:
        raise ValueError("control schedule must start at zero")
    if any(b.start_s <= a.start_s for a, b in pairwise(changes)):
        raise ValueError("control schedule times must be strictly increasing")
    physical_plant = plant or ChilledWaterPlant()
    # Validate every possible pump speed before advancing controls/clock.
    pump_commands = [controls.auto_pump]  # May be used as the shutdown fallback in either mode.
    pump_commands.extend(
        (
            controls.auto_pump
            if change.request.mode == ControlMode.AUTO
            else (change.request.manual_pump)
        )
        for change in changes
    )
    for pump in pump_commands:
        flow = physical_plant.pump.operating_point(pump, physical_plant.config.hydraulic_loop)
        if cfg.dt_s > physical_plant.maximum_timestep_s(flow.water_flow_kg_s):
            raise ValueError("dt_s exceeds passive mixing limit")
    controller = PlantController(
        lambda command: physical_plant.pump.operating_point(
            command,
            physical_plant.config.hydraulic_loop,
        ),
        controls,
    )
    state = PlantState(cfg.initial_supply_temperature_k, cfg.initial_return_temperature_k)
    control_state = PlantControlState()
    previous_flow = PumpObservation()
    samples: list[ControlledSample] = []
    cursor = 0
    for index in range(cfg.steps):
        elapsed = index * cfg.dt_s
        while cursor + 1 < len(changes) and elapsed >= changes[cursor + 1].start_s:
            cursor += 1
        change = changes[cursor]
        output = controller.step(
            control_state,
            change.request,
            state,
            previous_flow,
            heat_load_w=change.heat_load_w,
            dt_s=cfg.dt_s,
        )
        start = simulation_clock.now_s
        transition = physical_plant.step(state, output.inputs, cfg.dt_s)
        samples.append(
            ControlledSample(
                SimulationSample(start, simulation_clock.advance(), transition),
                output,
            )
        )
        state = transition.next_state
        previous_flow = transition.observations.pump
        control_state = output.state
    return tuple(samples)


def print_controlled_samples(samples: tuple[ControlledSample, ...], print_every: int) -> None:
    print("time_s plant pump chiller mode SP_c PV_c PID pump_u chiller_u flow CHWS_c CHWR_c alarms")
    previous_status: tuple[object, ...] | None = None
    for index, sample in enumerate(samples, 1):
        c, p = sample.control, sample.physical
        alarms = ",".join(a.identity for a in c.alarms if a.active) or "-"
        status = (
            c.plant_state,
            c.state.pump.state,
            c.state.chiller.state,
            c.request.mode,
            p.transition.inputs.heat_load_w,
            alarms,
        )
        if (
            index == 1
            or index == len(samples)
            or status != previous_status
            or index % print_every == 0
        ):
            t = p.transition
            print(
                f"{p.end_time_s:6.1f} {c.plant_state:8} {c.state.pump.state.value:8} "
                f"{c.state.chiller.state.value:8} {c.request.mode.value:6} "
                f"{c.pid.setpoint - 273.15:5.2f} {c.pid.process_variable - 273.15:5.2f} "
                f"{c.pid.output:5.3f} {t.inputs.pump_command.value:5.3f} "
                f"{t.inputs.chiller_command.value:5.3f} "
                f"{t.observations.pump.water_flow_kg_s:5.1f} "
                f"{t.next_state.supply_temperature_k - 273.15:6.2f} "
                f"{t.next_state.return_temperature_k - 273.15:6.2f} {alarms}"
            )
        previous_status = status
