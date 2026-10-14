from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise

from packages.control import BoundedProportionalController
from packages.domain import (
    ChillerCommand,
    FixedStepClock,
    PlantInputs,
    PlantState,
    PumpCommand,
    SimulationClock,
    SimulationSample,
)
from packages.domain.models import require_non_negative, require_positive
from packages.physics import ChilledWaterPlant


@dataclass(frozen=True)
class SimulationConfig:
    """Run parameters in SI; no controller is selected by default."""

    steps: int = 240
    dt_s: float = 1.0
    heat_load_w: float = 300_000.0
    pump_command: PumpCommand = field(default_factory=lambda: PumpCommand(0.8))
    chiller_command: ChillerCommand = field(default_factory=lambda: ChillerCommand(0.6))
    initial_supply_temperature_k: float = 282.15
    initial_return_temperature_k: float = 286.15

    def __post_init__(self) -> None:
        if not isinstance(self.steps, int) or isinstance(self.steps, bool) or self.steps <= 0:
            raise ValueError("steps must be a positive integer")
        require_positive("dt_s", self.dt_s)
        require_positive("initial_supply_temperature_k", self.initial_supply_temperature_k)
        require_positive("initial_return_temperature_k", self.initial_return_temperature_k)
        PlantInputs(self.heat_load_w, self.pump_command, self.chiller_command)


@dataclass(frozen=True)
class InputChange:
    """Inputs applied at the first step starting at/after elapsed start_s."""

    start_s: float
    inputs: PlantInputs

    def __post_init__(self) -> None:
        require_non_negative("start_s", self.start_s)


def run_simulation(
    config: SimulationConfig | None = None,
    *,
    plant: ChilledWaterPlant | None = None,
    controller: BoundedProportionalController | None = None,
    clock: SimulationClock | None = None,
    input_schedule: tuple[InputChange, ...] | None = None,
) -> tuple[SimulationSample, ...]:
    """Compose clock and plant; optional Phase 0 controller commands only the chiller."""
    cfg = config or SimulationConfig()
    simulation_clock = clock or FixedStepClock(step_s=cfg.dt_s)
    if simulation_clock.step_s != cfg.dt_s:
        raise ValueError("clock step_s must exactly match SimulationConfig.dt_s")
    if input_schedule is not None:
        if controller is not None:
            raise ValueError("a scripted schedule and a demo controller are mutually exclusive")
        if not input_schedule or input_schedule[0].start_s != 0.0:
            raise ValueError("input_schedule must start at zero")
        if any(b.start_s <= a.start_s for a, b in pairwise(input_schedule)):
            raise ValueError("input_schedule times must be strictly increasing")
    schedule = input_schedule or (
        InputChange(0.0, PlantInputs(cfg.heat_load_w, cfg.pump_command, cfg.chiller_command)),
    )
    physical_plant = plant or ChilledWaterPlant()
    state = PlantState(cfg.initial_supply_temperature_k, cfg.initial_return_temperature_k)
    schedule_index = 0
    samples: list[SimulationSample] = []
    for index in range(cfg.steps):
        elapsed_s = index * cfg.dt_s
        while (
            schedule_index + 1 < len(schedule) and elapsed_s >= schedule[schedule_index + 1].start_s
        ):
            schedule_index += 1
        inputs = schedule[schedule_index].inputs
        if controller is not None:
            # The existing controller API uses °C; conversion stays outside physics.
            inputs = PlantInputs(
                inputs.heat_load_w,
                inputs.pump_command,
                ChillerCommand(controller.command(state.supply_temperature_k - 273.15).value),
            )
        start_time_s = simulation_clock.now_s
        transition = physical_plant.step(state, inputs, simulation_clock.step_s)
        state = transition.next_state
        samples.append(SimulationSample(start_time_s, simulation_clock.advance(), transition))
    return tuple(samples)
