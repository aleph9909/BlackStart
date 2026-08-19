import math

import pytest

from packages.domain import NormalizedCommand, PlantInputs, PlantState
from packages.physics import ChilledWaterPlant


def _state() -> PlantState:
    return PlantState(
        supply_temperature_c=9.0,
        return_temperature_c=13.0,
        water_flow_kg_s=0.0,
        cooling_power_kw=0.0,
    )


def test_increasing_heat_load_raises_return_temperature_response() -> None:
    plant = ChilledWaterPlant()
    command = NormalizedCommand(0.6)

    nominal = plant.step(_state(), PlantInputs(heat_load_kw=300.0), command, dt_s=1.0)
    higher = plant.step(_state(), PlantInputs(heat_load_kw=350.0), command, dt_s=1.0)

    assert higher.return_temperature_c > nominal.return_temperature_c


def test_more_cooling_action_reduces_supply_temperature_more() -> None:
    plant = ChilledWaterPlant()
    inputs = PlantInputs(heat_load_kw=300.0)

    lower_action = plant.step(_state(), inputs, NormalizedCommand(0.4), dt_s=1.0)
    higher_action = plant.step(_state(), inputs, NormalizedCommand(0.8), dt_s=1.0)

    assert higher_action.supply_temperature_c < lower_action.supply_temperature_c


@pytest.mark.parametrize("command_value", [0.0, 0.1, 0.5, 1.0])
def test_flow_cannot_be_negative(command_value: float) -> None:
    plant = ChilledWaterPlant()

    state = plant.step(
        _state(),
        PlantInputs(heat_load_kw=300.0),
        NormalizedCommand(command_value),
        dt_s=1.0,
    )

    assert state.water_flow_kg_s >= 0.0


def test_temperature_and_flow_remain_finite_in_nominal_run() -> None:
    plant = ChilledWaterPlant()
    state = _state()
    inputs = PlantInputs(heat_load_kw=300.0)

    for _ in range(600):
        state = plant.step(state, inputs, NormalizedCommand(0.6), dt_s=1.0)

    assert math.isfinite(state.supply_temperature_c)
    assert math.isfinite(state.return_temperature_c)
    assert math.isfinite(state.water_flow_kg_s)


def test_two_node_energy_balance_conserves_modeled_external_energy() -> None:
    plant = ChilledWaterPlant()
    cfg = plant.config
    before = _state()
    inputs = PlantInputs(heat_load_kw=300.0)
    dt_s = 1.0

    after = plant.step(before, inputs, NormalizedCommand(0.6), dt_s=dt_s)

    stored_energy_change_kj = (
        cfg.supply_thermal_mass_kg
        * cfg.water_specific_heat_kj_per_kg_k
        * (after.supply_temperature_c - before.supply_temperature_c)
        + cfg.return_thermal_mass_kg
        * cfg.water_specific_heat_kj_per_kg_k
        * (after.return_temperature_c - before.return_temperature_c)
    )
    expected_external_energy_kj = (
        inputs.heat_load_kw - after.cooling_power_kw
    ) * dt_s

    assert stored_energy_change_kj == pytest.approx(
        expected_external_energy_kj,
        abs=1e-9,
    )
