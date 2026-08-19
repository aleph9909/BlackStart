from __future__ import annotations

import math
from dataclasses import dataclass


def _require_finite(name: str, value: float) -> None:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")


@dataclass(frozen=True)
class NormalizedCommand:
    """Dimensionless command constrained to the closed interval [0, 1]."""

    value: float

    def __post_init__(self) -> None:
        _require_finite("value", self.value)
        if not 0.0 <= self.value <= 1.0:
            raise ValueError("value must be between 0.0 and 1.0")


@dataclass(frozen=True)
class PlantInputs:
    """Exogenous physical inputs for one plant step."""

    heat_load_kw: float

    def __post_init__(self) -> None:
        _require_finite("heat_load_kw", self.heat_load_kw)
        if self.heat_load_kw < 0.0:
            raise ValueError("heat_load_kw must be non-negative")


@dataclass(frozen=True)
class PlantState:
    """Observed physical state of the simplified chilled-water loop."""

    supply_temperature_c: float
    return_temperature_c: float
    water_flow_kg_s: float
    cooling_power_kw: float

    def __post_init__(self) -> None:
        for name, value in (
            ("supply_temperature_c", self.supply_temperature_c),
            ("return_temperature_c", self.return_temperature_c),
            ("water_flow_kg_s", self.water_flow_kg_s),
            ("cooling_power_kw", self.cooling_power_kw),
        ):
            _require_finite(name, value)

        if self.water_flow_kg_s < 0.0:
            raise ValueError("water_flow_kg_s must be non-negative")
        if self.cooling_power_kw < 0.0:
            raise ValueError("cooling_power_kw must be non-negative")


@dataclass(frozen=True)
class SimulationSample:
    """One deterministic observation emitted by the simulator service."""

    sim_time_s: float
    heat_load_kw: float
    pump_command: float
    supply_temperature_c: float
    return_temperature_c: float
    water_flow_kg_s: float
    cooling_power_kw: float

    def __post_init__(self) -> None:
        for name, value in (
            ("sim_time_s", self.sim_time_s),
            ("heat_load_kw", self.heat_load_kw),
            ("pump_command", self.pump_command),
            ("supply_temperature_c", self.supply_temperature_c),
            ("return_temperature_c", self.return_temperature_c),
            ("water_flow_kg_s", self.water_flow_kg_s),
            ("cooling_power_kw", self.cooling_power_kw),
        ):
            _require_finite(name, value)

        if self.sim_time_s < 0.0:
            raise ValueError("sim_time_s must be non-negative")
        if self.heat_load_kw < 0.0:
            raise ValueError("heat_load_kw must be non-negative")
        if not 0.0 <= self.pump_command <= 1.0:
            raise ValueError("pump_command must be between 0.0 and 1.0")
        if self.water_flow_kg_s < 0.0:
            raise ValueError("water_flow_kg_s must be non-negative")
        if self.cooling_power_kw < 0.0:
            raise ValueError("cooling_power_kw must be non-negative")
