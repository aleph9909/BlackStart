from __future__ import annotations

import math
from dataclasses import dataclass, field


def require_finite(name: str, value: float) -> None:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")


def require_non_negative(name: str, value: float) -> None:
    require_finite(name, value)
    if value < 0.0:
        raise ValueError(f"{name} must be non-negative")


def require_positive(name: str, value: float) -> None:
    require_finite(name, value)
    if value <= 0.0:
        raise ValueError(f"{name} must be greater than zero")


@dataclass(frozen=True)
class NormalizedCommand:
    """Dimensionless command constrained to [0, 1]; retained for Phase 0 control."""

    value: float

    def __post_init__(self) -> None:
        require_finite("value", self.value)
        if not 0.0 <= self.value <= 1.0:
            raise ValueError("value must be between 0.0 and 1.0")


@dataclass(frozen=True)
class PumpCommand(NormalizedCommand):
    """Pump rotational speed as a fraction of full speed."""


@dataclass(frozen=True)
class ChillerCommand(NormalizedCommand):
    """Requested fraction of rated thermal cooling capacity."""


@dataclass(frozen=True)
class PlantInputs:
    """Independent physical inputs, held constant during one integration step."""

    heat_load_w: float
    pump_command: PumpCommand
    chiller_command: ChillerCommand

    def __post_init__(self) -> None:
        require_non_negative("heat_load_w", self.heat_load_w)
        if not isinstance(self.pump_command, PumpCommand):
            raise TypeError("pump_command must be a PumpCommand")
        if not isinstance(self.chiller_command, ChillerCommand):
            raise TypeError("chiller_command must be a ChillerCommand")


@dataclass(frozen=True)
class PumpState:
    """Quasi-steady operating point; head is differential head, not static pressure."""

    volume_flow_m3_s: float = 0.0
    water_flow_kg_s: float = 0.0
    head_m: float = 0.0
    differential_pressure_pa: float = 0.0

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            require_non_negative(name, getattr(self, name))


@dataclass(frozen=True)
class ChillerState:
    """Requested/actual cooling and instantaneous outlet before supply mixing."""

    requested_cooling_power_w: float = 0.0
    cooling_power_w: float = 0.0
    leaving_temperature_k: float | None = None

    def __post_init__(self) -> None:
        require_non_negative("requested_cooling_power_w", self.requested_cooling_power_w)
        require_non_negative("cooling_power_w", self.cooling_power_w)
        if self.cooling_power_w > self.requested_cooling_power_w:
            raise ValueError("actual cooling must not exceed requested cooling")
        if self.leaving_temperature_k is not None:
            require_positive("leaving_temperature_k", self.leaving_temperature_k)


@dataclass(frozen=True)
class PlantState:
    """Two well-mixed inventories in kelvin, plus algebraic equipment observations."""

    supply_temperature_k: float
    return_temperature_k: float
    pump: PumpState = field(default_factory=PumpState)
    chiller: ChillerState = field(default_factory=ChillerState)

    def __post_init__(self) -> None:
        require_positive("supply_temperature_k", self.supply_temperature_k)
        require_positive("return_temperature_k", self.return_temperature_k)


@dataclass(frozen=True)
class SimulationSample:
    """End-of-step temperatures and equipment/input values used over that interval."""

    sim_time_s: float
    inputs: PlantInputs
    state: PlantState

    def __post_init__(self) -> None:
        require_non_negative("sim_time_s", self.sim_time_s)
