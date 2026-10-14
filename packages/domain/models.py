from __future__ import annotations

import math
from dataclasses import dataclass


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
class PumpObservation:
    """Quasi-steady operating point; head is differential head, not static pressure."""

    volume_flow_m3_s: float = 0.0
    water_flow_kg_s: float = 0.0
    head_m: float = 0.0
    differential_pressure_pa: float = 0.0

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            require_non_negative(name, getattr(self, name))


@dataclass(frozen=True)
class ChillerObservation:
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
    """Dynamic temperatures of the two inventories at a single simulation instant."""

    supply_temperature_k: float
    return_temperature_k: float

    def __post_init__(self) -> None:
        require_positive("supply_temperature_k", self.supply_temperature_k)
        require_positive("return_temperature_k", self.return_temperature_k)


@dataclass(frozen=True)
class EquipmentObservations:
    """Algebraic equipment behavior used during one integration interval."""

    pump: PumpObservation
    chiller: ChillerObservation


@dataclass(frozen=True)
class StepResult:
    """Physical transition; observations derive from previous_state and interval inputs."""

    previous_state: PlantState
    inputs: PlantInputs
    observations: EquipmentObservations
    next_state: PlantState


@dataclass(frozen=True)
class SimulationSample:
    """Transition over [start_time_s, end_time_s), with next_state at end_time_s."""

    start_time_s: float
    end_time_s: float
    transition: StepResult

    def __post_init__(self) -> None:
        require_non_negative("start_time_s", self.start_time_s)
        require_non_negative("end_time_s", self.end_time_s)
        if self.end_time_s <= self.start_time_s:
            raise ValueError("end_time_s must be greater than start_time_s")
