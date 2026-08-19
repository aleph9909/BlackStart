from __future__ import annotations

import math
from dataclasses import dataclass

from packages.control import BoundedProportionalController
from packages.domain import (
    FixedStepClock,
    PlantInputs,
    PlantState,
    SimulationClock,
    SimulationSample,
)
from packages.physics import ChilledWaterPlant


@dataclass(frozen=True)
class SimulationConfig:
    """Top-level deterministic run configuration."""

    steps: int = 180
    dt_s: float = 1.0
    heat_load_kw: float = 300.0
    initial_supply_temperature_c: float = 9.0
    initial_return_temperature_c: float = 13.0

    def __post_init__(self) -> None:
        if self.steps <= 0:
            raise ValueError("steps must be greater than zero")
        for name, value in (
            ("dt_s", self.dt_s),
            ("heat_load_kw", self.heat_load_kw),
            ("initial_supply_temperature_c", self.initial_supply_temperature_c),
            ("initial_return_temperature_c", self.initial_return_temperature_c),
        ):
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite")
        if self.dt_s <= 0.0:
            raise ValueError("dt_s must be greater than zero")
        if self.heat_load_kw < 0.0:
            raise ValueError("heat_load_kw must be non-negative")


def run_simulation(
    config: SimulationConfig | None = None,
    *,
    plant: ChilledWaterPlant | None = None,
    controller: BoundedProportionalController | None = None,
    clock: SimulationClock | None = None,
) -> tuple[SimulationSample, ...]:
    """Run a deterministic fixed-step simulation and return every emitted sample."""

    run_config = config or SimulationConfig()
    simulation_clock = clock or FixedStepClock(step_s=run_config.dt_s)
    if not math.isclose(simulation_clock.step_s, run_config.dt_s, rel_tol=0.0, abs_tol=0.0):
        raise ValueError("clock step_s must exactly match SimulationConfig.dt_s")

    physical_plant = plant or ChilledWaterPlant()
    control = controller or BoundedProportionalController()
    inputs = PlantInputs(heat_load_kw=run_config.heat_load_kw)
    state = PlantState(
        supply_temperature_c=run_config.initial_supply_temperature_c,
        return_temperature_c=run_config.initial_return_temperature_c,
        water_flow_kg_s=0.0,
        cooling_power_kw=0.0,
    )

    samples: list[SimulationSample] = []
    for _ in range(run_config.steps):
        command = control.command(state.supply_temperature_c)
        state = physical_plant.step(
            state=state,
            inputs=inputs,
            command=command,
            dt_s=simulation_clock.step_s,
        )
        now_s = simulation_clock.advance()
        samples.append(
            SimulationSample(
                sim_time_s=now_s,
                heat_load_kw=inputs.heat_load_kw,
                pump_command=command.value,
                supply_temperature_c=state.supply_temperature_c,
                return_temperature_c=state.return_temperature_c,
                water_flow_kg_s=state.water_flow_kg_s,
                cooling_power_kw=state.cooling_power_kw,
            )
        )

    return tuple(samples)
