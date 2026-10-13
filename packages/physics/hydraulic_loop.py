from __future__ import annotations

from dataclasses import dataclass

from packages.domain.models import require_positive


@dataclass(frozen=True)
class HydraulicLoopConfig:
    """Closed-loop system curve and fluid properties, separate from the pump curve."""

    system_resistance_s2_m5: float = 50_000.0
    water_density_kg_m3: float = 1_000.0
    gravity_m_s2: float = 9.81

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            require_positive(name, getattr(self, name))
