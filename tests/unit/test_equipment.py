import math
from dataclasses import replace

import pytest

from packages.domain import ChillerCommand, PumpCommand
from packages.physics import (
    CentrifugalPump,
    Chiller,
    ChillerConfig,
    HydraulicLoopConfig,
    PumpConfig,
)


def test_pump_operating_point_solves_both_curves_and_pressure_conversion() -> None:
    pump = CentrifugalPump()
    loop = HydraulicLoopConfig()
    for speed in (0, 0.01, 0.25, 0.5, 1):
        state = pump.operating_point(PumpCommand(speed), loop)
        cfg = pump.config
        assert state.head_m == pytest.approx(
            cfg.full_speed_shutoff_head_m * speed**2
            - cfg.pump_curve_coefficient_s2_m5 * state.volume_flow_m3_s**2
        )
        assert state.head_m == pytest.approx(
            loop.system_resistance_s2_m5 * state.volume_flow_m3_s**2
        )
        assert state.water_flow_kg_s == pytest.approx(
            loop.water_density_kg_m3 * state.volume_flow_m3_s
        )
        assert state.differential_pressure_pa == pytest.approx(
            loop.water_density_kg_m3 * loop.gravity_m_s2 * state.head_m
        )
    full = pump.operating_point(PumpCommand(1), loop)
    assert full.water_flow_kg_s == pytest.approx(20)
    assert full.head_m == pytest.approx(20)
    assert full.differential_pressure_pa == pytest.approx(196_200)


def test_pump_zero_speed_and_affinity_behavior() -> None:
    pump = CentrifugalPump()
    loop = HydraulicLoopConfig()
    zero = pump.operating_point(PumpCommand(0), loop)
    half = pump.operating_point(PumpCommand(0.5), loop)
    full = pump.operating_point(PumpCommand(1), loop)
    assert zero.water_flow_kg_s == zero.head_m == zero.differential_pressure_pa == 0
    assert half.water_flow_kg_s == pytest.approx(full.water_flow_kg_s / 2)
    assert half.head_m == pytest.approx(full.head_m / 4)
    flows = [pump.operating_point(PumpCommand(i / 100), loop).water_flow_kg_s for i in range(101)]
    assert flows == sorted(flows)
    assert all(math.isfinite(flow) and flow >= 0 for flow in flows)


def test_increased_system_resistance_changes_flow_without_mutating_pump_curve() -> None:
    config = PumpConfig()
    pump = CentrifugalPump(config)
    loop = HydraulicLoopConfig()
    resistant_loop = replace(loop, system_resistance_s2_m5=100_000)
    command = PumpCommand(1)
    nominal = pump.operating_point(command, loop)
    resistant = pump.operating_point(command, resistant_loop)
    assert resistant.water_flow_kg_s < nominal.water_flow_kg_s
    assert pump.config is config
    assert pump.config == PumpConfig()
    assert not hasattr(config, "system_resistance_s2_m5")
    assert loop == HydraulicLoopConfig()


@pytest.mark.parametrize("flow", [0, 0.1, 2, 16, 20])
@pytest.mark.parametrize("entering_k", [277.15, 277.2, 282.15, 286.15])
@pytest.mark.parametrize("action", [0, 0.6, 1])
def test_chiller_capacity_flow_temperature_and_finiteness_invariants(
    flow: float,
    entering_k: float,
    action: float,
) -> None:
    chiller = Chiller()
    result = chiller.cooling(ChillerCommand(action), flow, entering_k, 4_186)
    assert result.requested_cooling_power_w == 500_000 * action
    assert 0 <= result.cooling_power_w <= 500_000 * action
    assert result.cooling_power_w <= flow * 4_186 * 8
    assert math.isfinite(result.cooling_power_w)
    if flow == 0:
        assert result.cooling_power_w == 0
        assert result.leaving_temperature_k is None
    else:
        assert result.leaving_temperature_k >= 277.15
        assert result.leaving_temperature_k <= entering_k
        assert result.cooling_power_w == pytest.approx(
            flow * 4_186 * (entering_k - result.leaving_temperature_k),
            abs=1e-7,
        )


def test_chiller_zero_command_leaves_entering_water_unchanged() -> None:
    result = Chiller().cooling(ChillerCommand(0), 20, 286.15, 4_186)
    assert result.cooling_power_w == 0
    assert result.leaving_temperature_k == 286.15


def test_chiller_is_limited_by_sensible_heat_above_equipment_floor() -> None:
    result = Chiller().cooling(ChillerCommand(1), 20, 277.25, 4_186)
    assert result.cooling_power_w == pytest.approx(20 * 4_186 * 0.1)
    assert result.leaving_temperature_k == pytest.approx(277.15)


@pytest.mark.parametrize("config_type", [PumpConfig, ChillerConfig, HydraulicLoopConfig])
@pytest.mark.parametrize("value", [0, -1, math.nan, math.inf])
def test_equipment_parameters_reject_non_physical_values(config_type: type, value: float) -> None:
    config = config_type()
    for name in config.__dataclass_fields__:
        with pytest.raises(ValueError):
            replace(config, **{name: value})


@pytest.mark.parametrize("entering_k", [276.15, 277.15])
@pytest.mark.parametrize("action", [0, 0.6, 1])
def test_chiller_does_not_heat_water_already_at_or_below_its_cooling_envelope(
    entering_k: float,
    action: float,
) -> None:
    result = Chiller().cooling(ChillerCommand(action), 20, entering_k, 4_186)
    assert result.cooling_power_w == 0
    assert result.leaving_temperature_k == entering_k
    assert result.requested_cooling_power_w == action * 500_000
