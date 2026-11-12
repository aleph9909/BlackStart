from __future__ import annotations

from dataclasses import dataclass, field

from packages.domain import (
    EquipmentObservations,
    PlantInputs,
    PlantState,
    PumpCommand,
    PumpObservation,
    StepResult,
)
from packages.domain.models import require_non_negative, require_positive
from packages.physics.chiller import Chiller, ChillerConfig
from packages.physics.hydraulic_loop import HydraulicLoopConfig
from packages.physics.pump import CentrifugalPump, PumpConfig


@dataclass(frozen=True)
class PlantConfig:
    """SI thermal parameters and independently configured equipment."""

    water_specific_heat_j_per_kg_k: float = 4_186.0
    supply_thermal_mass_kg: float = 500.0
    return_thermal_mass_kg: float = 500.0
    pump: PumpConfig = field(default_factory=PumpConfig)
    hydraulic_loop: HydraulicLoopConfig = field(default_factory=HydraulicLoopConfig)
    chiller: ChillerConfig = field(default_factory=ChillerConfig)

    def __post_init__(self) -> None:
        for name in (
            "water_specific_heat_j_per_kg_k",
            "supply_thermal_mass_kg",
            "return_thermal_mass_kg",
        ):
            require_positive(name, getattr(self, name))


class ChilledWaterPlant:
    """Conservative two-node explicit Euler model, with algebraic pump and evaporator."""

    def __init__(self, config: PlantConfig | None = None) -> None:
        self.config = config or PlantConfig()
        self.pump = CentrifugalPump(self.config.pump)
        self.chiller = Chiller(self.config.chiller)

    def operating_point(self, command: PumpCommand) -> PumpObservation:
        return self.pump.operating_point(command, self.config.hydraulic_loop)

    def maximum_timestep_s(self, water_flow_kg_s: float) -> float:
        """Non-oscillatory passive mixing limit; no transport restriction at zero flow."""
        require_non_negative("water_flow_kg_s", water_flow_kg_s)
        if water_flow_kg_s == 0.0:
            return float("inf")
        cfg = self.config
        return 1.0 / (
            water_flow_kg_s * (1.0 / cfg.supply_thermal_mass_kg + 1.0 / cfg.return_thermal_mass_kg)
        )

    def step(self, state: PlantState, inputs: PlantInputs, dt_s: float) -> StepResult:
        require_positive("dt_s", dt_s)
        cfg = self.config
        pump = self.operating_point(inputs.pump_command)
        maximum_dt_s = self.maximum_timestep_s(pump.water_flow_kg_s)
        if dt_s > maximum_dt_s:
            raise ValueError(f"dt_s exceeds passive mixing limit ({maximum_dt_s:g} s)")
        chiller = self.chiller.cooling(
            inputs.chiller_command,
            pump.water_flow_kg_s,
            state.return_temperature_k,
            cfg.water_specific_heat_j_per_kg_k,
        )
        transported_heat_w = (
            pump.water_flow_kg_s
            * cfg.water_specific_heat_j_per_kg_k
            * (state.return_temperature_k - state.supply_temperature_k)
        )
        supply_rate_k_s = (transported_heat_w - chiller.cooling_power_w) / (
            cfg.supply_thermal_mass_kg * cfg.water_specific_heat_j_per_kg_k
        )
        return_rate_k_s = (inputs.heat_load_w - transported_heat_w) / (
            cfg.return_thermal_mass_kg * cfg.water_specific_heat_j_per_kg_k
        )
        next_state = PlantState(
            supply_temperature_k=state.supply_temperature_k + supply_rate_k_s * dt_s,
            return_temperature_k=state.return_temperature_k + return_rate_k_s * dt_s,
        )
        return StepResult(
            previous_state=state,
            inputs=inputs,
            observations=EquipmentObservations(pump=pump, chiller=chiller),
            next_state=next_state,
        )
