from __future__ import annotations

import math
from dataclasses import dataclass

from packages.domain import NormalizedCommand, PlantInputs, PlantState


@dataclass(frozen=True)
class PlantConfig:
    """Engineering assumptions for the Phase 0 chilled-water model."""

    water_specific_heat_kj_per_kg_k: float = 4.186
    rated_flow_kg_s: float = 20.0
    rated_cooling_power_kw: float = 500.0
    supply_thermal_mass_kg: float = 500.0
    return_thermal_mass_kg: float = 500.0

    def __post_init__(self) -> None:
        for name, value in (
            ("water_specific_heat_kj_per_kg_k", self.water_specific_heat_kj_per_kg_k),
            ("rated_flow_kg_s", self.rated_flow_kg_s),
            ("rated_cooling_power_kw", self.rated_cooling_power_kw),
            ("supply_thermal_mass_kg", self.supply_thermal_mass_kg),
            ("return_thermal_mass_kg", self.return_thermal_mass_kg),
        ):
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} must be finite and greater than zero")


class ChilledWaterPlant:
    """Two-node deterministic thermal model of a chilled-water loop."""

    def __init__(self, config: PlantConfig | None = None) -> None:
        self.config = config or PlantConfig()

    def step(
        self,
        state: PlantState,
        inputs: PlantInputs,
        command: NormalizedCommand,
        dt_s: float,
    ) -> PlantState:
        if not math.isfinite(dt_s) or dt_s <= 0.0:
            raise ValueError("dt_s must be finite and greater than zero")

        cfg = self.config
        flow_kg_s = command.value * cfg.rated_flow_kg_s
        cooling_power_kw = command.value * cfg.rated_cooling_power_kw

        temperature_difference_k = state.return_temperature_c - state.supply_temperature_c
        transported_heat_kw = (
            flow_kg_s
            * cfg.water_specific_heat_kj_per_kg_k
            * temperature_difference_k
        )

        return_temperature_rate_c_s = (
            inputs.heat_load_kw - transported_heat_kw
        ) / (
            cfg.return_thermal_mass_kg
            * cfg.water_specific_heat_kj_per_kg_k
        )
        supply_temperature_rate_c_s = (
            transported_heat_kw - cooling_power_kw
        ) / (
            cfg.supply_thermal_mass_kg
            * cfg.water_specific_heat_kj_per_kg_k
        )

        return PlantState(
            supply_temperature_c=(
                state.supply_temperature_c + supply_temperature_rate_c_s * dt_s
            ),
            return_temperature_c=(
                state.return_temperature_c + return_temperature_rate_c_s * dt_s
            ),
            water_flow_kg_s=flow_kg_s,
            cooling_power_kw=cooling_power_kw,
        )
