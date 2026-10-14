from __future__ import annotations

import math
from dataclasses import dataclass

from packages.domain import NormalizedCommand


@dataclass(frozen=True)
class ProportionalControllerConfig:
    """Configuration for the Phase 0 bounded proportional controller."""

    target_supply_temperature_c: float = 7.0
    base_command: float = 0.60
    proportional_gain_per_c: float = 0.12
    minimum_command: float = 0.10
    maximum_command: float = 1.00

    def __post_init__(self) -> None:
        for name, value in (
            ("target_supply_temperature_c", self.target_supply_temperature_c),
            ("base_command", self.base_command),
            ("proportional_gain_per_c", self.proportional_gain_per_c),
            ("minimum_command", self.minimum_command),
            ("maximum_command", self.maximum_command),
        ):
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite")

        if self.proportional_gain_per_c < 0.0:
            raise ValueError("proportional_gain_per_c must be non-negative")
        if not 0.0 <= self.minimum_command <= self.maximum_command <= 1.0:
            raise ValueError("controller bounds must satisfy 0 <= minimum <= maximum <= 1")
        if not self.minimum_command <= self.base_command <= self.maximum_command:
            raise ValueError("base_command must lie inside controller bounds")


class BoundedProportionalController:
    """Produce a bounded capacity request from supply-temperature error."""

    def __init__(self, config: ProportionalControllerConfig | None = None) -> None:
        self.config = config or ProportionalControllerConfig()

    def command(self, supply_temperature_c: float) -> NormalizedCommand:
        if not math.isfinite(supply_temperature_c):
            raise ValueError("supply_temperature_c must be finite")

        cfg = self.config
        error_c = supply_temperature_c - cfg.target_supply_temperature_c
        raw_command = cfg.base_command + cfg.proportional_gain_per_c * error_c
        bounded_command = min(cfg.maximum_command, max(cfg.minimum_command, raw_command))
        return NormalizedCommand(bounded_command)
