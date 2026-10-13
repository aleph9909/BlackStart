import math
from dataclasses import fields, replace

import pytest

from packages.domain import ChillerCommand, PlantInputs, PlantState, PumpCommand
from packages.physics import ChilledWaterPlant, PlantConfig


def _state() -> PlantState:
    return PlantState(supply_temperature_k=282.15, return_temperature_k=286.15)


def _inputs(load_w: float = 300_000, pump: float = 0.8, chiller: float = 0.6) -> PlantInputs:
    return PlantInputs(load_w, PumpCommand(pump), ChillerCommand(chiller))


def _energy_change_j(plant: ChilledWaterPlant, before: PlantState, after: PlantState) -> float:
    cfg = plant.config
    return cfg.water_specific_heat_j_per_kg_k * (
        cfg.supply_thermal_mass_kg * (after.supply_temperature_k - before.supply_temperature_k)
        + cfg.return_thermal_mass_kg * (after.return_temperature_k - before.return_temperature_k)
    )


def test_increasing_heat_load_raises_return_temperature_response() -> None:
    plant = ChilledWaterPlant()
    nominal = plant.step(_state(), _inputs(), dt_s=1)
    higher = plant.step(_state(), _inputs(load_w=350_000), dt_s=1)
    assert higher.next_state.return_temperature_k > nominal.next_state.return_temperature_k
    assert higher.next_state.supply_temperature_k == nominal.next_state.supply_temperature_k


def test_more_cooling_reduces_supply_temperature_with_flow_held_fixed() -> None:
    plant = ChilledWaterPlant()
    lower = plant.step(_state(), _inputs(chiller=0.4), dt_s=1)
    higher = plant.step(_state(), _inputs(chiller=0.8), dt_s=1)
    assert higher.next_state.supply_temperature_k < lower.next_state.supply_temperature_k
    assert higher.next_state.return_temperature_k == lower.next_state.return_temperature_k
    assert higher.observations.pump == lower.observations.pump


def test_commands_are_independent_even_when_cooling_is_flow_limited() -> None:
    plant = ChilledWaterPlant()
    inputs = _inputs(pump=0.1, chiller=1)
    low_flow = plant.step(_state(), inputs, 1)
    high_flow = plant.step(_state(), _inputs(pump=1, chiller=1), 1)
    assert inputs.pump_command.value == 0.1
    assert inputs.chiller_command.value == 1
    assert low_flow.observations.chiller.requested_cooling_power_w == 500_000
    assert (
        low_flow.observations.chiller.requested_cooling_power_w
        == high_flow.observations.chiller.requested_cooling_power_w
    )
    assert (
        low_flow.observations.chiller.cooling_power_w
        < high_flow.observations.chiller.cooling_power_w
    )


@pytest.mark.parametrize("pump", [0, 0.1, 0.5, 1])
@pytest.mark.parametrize("chiller", [0, 0.2, 1])
@pytest.mark.parametrize("dt_s", [0.1, 1, 10])
def test_whole_loop_conservation_with_unequal_masses(
    pump: float, chiller: float, dt_s: float
) -> None:
    plant = ChilledWaterPlant(PlantConfig(supply_thermal_mass_kg=400, return_thermal_mass_kg=900))
    before = _state()
    inputs = _inputs(load_w=350_000, pump=pump, chiller=chiller)
    after = plant.step(before, inputs, dt_s)
    expected_j = (inputs.heat_load_w - after.observations.chiller.cooling_power_w) * dt_s
    # Kelvin subtraction and multiplication by MJ/K inventories incur float roundoff.
    assert _energy_change_j(plant, before, after.next_state) == pytest.approx(expected_j, abs=1e-6)


def test_insufficient_cooling_increases_stored_energy_over_many_steps() -> None:
    plant = ChilledWaterPlant()
    before = state = _state()
    external_j = 0.0
    inputs = _inputs(load_w=400_000, chiller=0.6)
    for _ in range(240):
        result = plant.step(state, inputs, 1)
        state = result.next_state
        external_j += inputs.heat_load_w - result.observations.chiller.cooling_power_w
    assert external_j > 0
    assert _energy_change_j(plant, before, state) == pytest.approx(external_j, abs=1e-5)


def test_balanced_load_and_cooling_can_hold_a_thermal_equilibrium() -> None:
    plant = ChilledWaterPlant()
    supply_k = 282.15
    return_k = supply_k + 300_000 / (16 * plant.config.water_specific_heat_j_per_kg_k)
    before = PlantState(supply_k, return_k)
    after = plant.step(before, _inputs(), 1)
    assert after.next_state.supply_temperature_k == pytest.approx(supply_k)
    assert after.next_state.return_temperature_k == pytest.approx(return_k)


@pytest.mark.parametrize("before", [PlantState(282.15, 286.15), PlantState(286.15, 282.15)])
def test_passive_transport_moves_heat_from_hotter_to_colder_without_external_energy(
    before: PlantState,
) -> None:
    plant = ChilledWaterPlant()
    after = plant.step(before, _inputs(load_w=0, chiller=0), 1)
    assert abs(after.next_state.return_temperature_k - after.next_state.supply_temperature_k) < abs(
        before.return_temperature_k - before.supply_temperature_k
    )
    assert _energy_change_j(plant, before, after.next_state) == pytest.approx(0, abs=1e-7)


def test_zero_flow_stops_transport_and_active_cooling_but_load_heats_return_inventory() -> None:
    before = _state()
    after = ChilledWaterPlant().step(before, _inputs(pump=0, chiller=1), 1)
    assert after.next_state.supply_temperature_k == before.supply_temperature_k
    assert after.next_state.return_temperature_k > before.return_temperature_k
    assert after.observations.pump.water_flow_kg_s == 0
    assert after.observations.chiller.cooling_power_w == 0
    assert after.observations.chiller.leaving_temperature_k is None


@pytest.mark.parametrize("dt_s", [0.1, 1, 12.5])
def test_unloaded_full_cooling_run_preserves_equipment_floor_without_temperature_clamps(
    dt_s: float,
) -> None:
    plant = ChilledWaterPlant()
    state = _state()
    for _ in range(math.ceil(3_600 / dt_s)):
        result = plant.step(state, _inputs(load_w=0, pump=1, chiller=1), dt_s)
        state = result.next_state
        assert state.supply_temperature_k >= plant.config.chiller.minimum_leaving_temperature_k
        assert state.return_temperature_k >= plant.config.chiller.minimum_leaving_temperature_k
    assert state.supply_temperature_k == pytest.approx(277.15, abs=1e-8)
    assert state.return_temperature_k == pytest.approx(277.15, abs=1e-8)
    assert math.isfinite(result.observations.pump.water_flow_kg_s)


def test_timestep_limit_rejects_oscillatory_mixing_and_accepts_boundary() -> None:
    plant = ChilledWaterPlant()
    assert plant.maximum_timestep_s(20) == 12.5
    assert plant.maximum_timestep_s(0) == math.inf
    plant.step(_state(), _inputs(pump=1), 12.5)
    with pytest.raises(ValueError, match="mixing limit"):
        plant.step(_state(), _inputs(pump=1), 12.5001)


def test_euler_converges_to_exact_passive_mixing_solution_as_timestep_decreases() -> None:
    plant = ChilledWaterPlant()
    before = _state()
    exact_difference_k = 4 * math.exp(-16 * (1 / 500 + 1 / 500) * 10)
    errors = []
    for dt_s in (1, 0.5, 0.1):
        state = before
        for _ in range(round(10 / dt_s)):
            state = plant.step(state, _inputs(load_w=0, chiller=0), dt_s).next_state
        errors.append(
            abs(state.return_temperature_k - state.supply_temperature_k - exact_difference_k)
        )
    assert errors[2] < errors[1] < errors[0]


@pytest.mark.parametrize("dt_s", [0, -1, math.nan, math.inf])
def test_invalid_timestep_is_rejected(dt_s: float) -> None:
    with pytest.raises(ValueError):
        ChilledWaterPlant().step(_state(), _inputs(), dt_s)


@pytest.mark.parametrize(
    "before",
    [
        PlantState(276.15, 286.15),
        PlantState(282.15, 276.15),
        PlantState(276.15, 276.15),
    ],
)
@pytest.mark.parametrize("pump", [0, 0.8])
def test_plant_accepts_water_below_chiller_floor_and_conserves_energy(
    before: PlantState,
    pump: float,
) -> None:
    plant = ChilledWaterPlant()
    inputs = _inputs(load_w=300_000, pump=pump, chiller=1)
    result = plant.step(before, inputs, 1)
    assert result.previous_state == before
    assert _energy_change_j(plant, before, result.next_state) == pytest.approx(
        inputs.heat_load_w - result.observations.chiller.cooling_power_w,
        abs=1e-6,
    )
    if before.return_temperature_k < plant.config.chiller.minimum_leaving_temperature_k:
        assert result.observations.chiller.cooling_power_w == 0
        expected_outlet = before.return_temperature_k if pump > 0 else None
        assert result.observations.chiller.leaving_temperature_k == expected_outlet


def test_chiller_floor_configuration_does_not_become_a_plant_validity_bound() -> None:
    plant = ChilledWaterPlant(
        PlantConfig(
            chiller=replace(
                ChilledWaterPlant().config.chiller, minimum_leaving_temperature_k=290.15
            ),
        )
    )
    before = _state()
    result = plant.step(before, _inputs(), 1)
    assert result.observations.chiller.cooling_power_w == 0
    assert result.next_state.supply_temperature_k > before.supply_temperature_k


def test_observations_use_previous_state_and_dynamic_state_contains_only_temperatures() -> None:
    plant = ChilledWaterPlant()
    before = _state()
    inputs = _inputs(load_w=400_000)
    result = plant.step(before, inputs, 1)
    assert {field.name for field in fields(result.next_state)} == {
        "supply_temperature_k",
        "return_temperature_k",
    }
    assert result.previous_state is before
    assert result.inputs is inputs
    actual_outlet_k = result.observations.chiller.leaving_temperature_k
    cooling_drop_k = result.observations.chiller.cooling_power_w / (
        result.observations.pump.water_flow_kg_s * plant.config.water_specific_heat_j_per_kg_k
    )
    assert actual_outlet_k == pytest.approx(before.return_temperature_k - cooling_drop_k)
    assert actual_outlet_k != pytest.approx(result.next_state.return_temperature_k - cooling_drop_k)
    assert before == _state()  # Integration does not mutate the input state.
