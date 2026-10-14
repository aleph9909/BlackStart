from __future__ import annotations

import math
from dataclasses import dataclass

from packages.domain import PumpCommand, PumpObservation
from packages.domain.models import require_positive
from packages.physics.hydraulic_loop import HydraulicLoopConfig


@dataclass(frozen=True)
class PumpConfig:
    """Intrinsic illustrative pump curve; its quadratic coefficient is in s²/m⁵."""

    full_speed_shutoff_head_m: float = 30.0
    pump_curve_coefficient_s2_m5: float = 25_000.0

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            require_positive(name, getattr(self, name))


class CentrifugalPump:
    """Solve H_p = H_0*u² - a*q² = H_system = R*q² (no static lift)."""

    def __init__(self, config: PumpConfig | None = None) -> None:
        self.config = config or PumpConfig()

    def operating_point(self, command: PumpCommand, loop: HydraulicLoopConfig) -> PumpObservation:
        cfg = self.config
        flow_m3_s = command.value * math.sqrt(
            cfg.full_speed_shutoff_head_m
            / (cfg.pump_curve_coefficient_s2_m5 + loop.system_resistance_s2_m5)
        )
        head_m = loop.system_resistance_s2_m5 * flow_m3_s**2
        return PumpObservation(
            volume_flow_m3_s=flow_m3_s,
            water_flow_kg_s=loop.water_density_kg_m3 * flow_m3_s,
            head_m=head_m,
            differential_pressure_pa=loop.water_density_kg_m3 * loop.gravity_m_s2 * head_m,
        )
