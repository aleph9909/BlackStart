from __future__ import annotations

import math
from dataclasses import dataclass

from packages.domain import PumpCommand, PumpState
from packages.domain.models import require_positive


@dataclass(frozen=True)
class PumpConfig:
    """Illustrative closed-loop quadratic curves; coefficients are in s²/m⁵."""

    full_speed_shutoff_head_m: float = 30.0
    pump_curve_coefficient_s2_m5: float = 25_000.0
    system_resistance_s2_m5: float = 50_000.0
    water_density_kg_m3: float = 1_000.0
    gravity_m_s2: float = 9.81

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            require_positive(name, getattr(self, name))


class CentrifugalPump:
    """Solve H_p = H_0*u² - a*q² = H_system = R*q² (no static lift)."""

    def __init__(self, config: PumpConfig | None = None) -> None:
        self.config = config or PumpConfig()

    def operating_point(self, command: PumpCommand) -> PumpState:
        cfg = self.config
        flow_m3_s = command.value * math.sqrt(
            cfg.full_speed_shutoff_head_m
            / (cfg.pump_curve_coefficient_s2_m5 + cfg.system_resistance_s2_m5)
        )
        head_m = cfg.system_resistance_s2_m5 * flow_m3_s**2
        return PumpState(
            volume_flow_m3_s=flow_m3_s,
            water_flow_kg_s=cfg.water_density_kg_m3 * flow_m3_s,
            head_m=head_m,
            differential_pressure_pa=cfg.water_density_kg_m3 * cfg.gravity_m_s2 * head_m,
        )
