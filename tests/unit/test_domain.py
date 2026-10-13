import math

import pytest

from packages.domain import ChillerCommand, NormalizedCommand, PlantInputs, PlantState, PumpCommand


@pytest.mark.parametrize("command_type", [NormalizedCommand, PumpCommand, ChillerCommand])
@pytest.mark.parametrize("value", [-0.001, 1.001, math.nan, math.inf])
def test_actuator_commands_reject_out_of_range_or_non_finite(
    command_type: type, value: float
) -> None:
    with pytest.raises(ValueError):
        command_type(value)


def test_actuator_types_cannot_be_swapped_at_the_plant_boundary() -> None:
    with pytest.raises(TypeError, match="PumpCommand"):
        PlantInputs(300_000, ChillerCommand(0.6), PumpCommand(0.8))


@pytest.mark.parametrize("load", [-1, math.inf, math.nan])
def test_load_rejects_negative_or_non_finite_values(load: float) -> None:
    with pytest.raises(ValueError):
        PlantInputs(load, PumpCommand(0), ChillerCommand(0))


@pytest.mark.parametrize("temperature", [0, -1, math.inf, math.nan])
def test_temperatures_must_be_positive_and_finite_kelvin(temperature: float) -> None:
    with pytest.raises(ValueError):
        PlantState(temperature, 286.15)
