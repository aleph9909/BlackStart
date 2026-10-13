from __future__ import annotations

from dataclasses import dataclass

from packages.domain import ChillerCommand, ChillerObservation
from packages.domain.models import require_non_negative, require_positive


@dataclass(frozen=True)
class ChillerConfig:
    """Ideal evaporator envelope, not a startup permissive or a PLC interlock."""

    rated_cooling_power_w: float = 500_000.0
    maximum_evaporator_temperature_drop_k: float = 8.0
    minimum_leaving_temperature_k: float = 277.15  # Illustrative 4 °C equipment envelope.

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            require_positive(name, getattr(self, name))


class Chiller:
    """Cooling respects the leaving envelope; colder inlet water passes without heating."""

    def __init__(self, config: ChillerConfig | None = None) -> None:
        self.config = config or ChillerConfig()

    def cooling(
        self,
        command: ChillerCommand,
        water_flow_kg_s: float,
        entering_temperature_k: float,
        water_specific_heat_j_per_kg_k: float,
    ) -> ChillerObservation:
        require_non_negative("water_flow_kg_s", water_flow_kg_s)
        require_positive("entering_temperature_k", entering_temperature_k)
        require_positive("water_specific_heat_j_per_kg_k", water_specific_heat_j_per_kg_k)
        cfg = self.config
        requested_w = command.value * cfg.rated_cooling_power_w
        if water_flow_kg_s == 0.0:
            return ChillerObservation(requested_cooling_power_w=requested_w)

        # This is a cooling-only model. Water already below the envelope passes unchanged.
        usable_drop_k = min(
            cfg.maximum_evaporator_temperature_drop_k,
            max(0.0, entering_temperature_k - cfg.minimum_leaving_temperature_k),
        )
        heat_capacity_flow_w_k = water_flow_kg_s * water_specific_heat_j_per_kg_k
        actual_w = min(requested_w, heat_capacity_flow_w_k * usable_drop_k)
        return ChillerObservation(
            requested_cooling_power_w=requested_w,
            cooling_power_w=actual_w,
            leaving_temperature_k=entering_temperature_k - actual_w / heat_capacity_flow_w_k,
        )
