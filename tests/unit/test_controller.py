import pytest

from packages.control import BoundedProportionalController, ProportionalControllerConfig


def test_controller_respects_hard_command_bounds() -> None:
    controller = BoundedProportionalController(
        ProportionalControllerConfig(
            target_supply_temperature_c=7.0,
            base_command=0.6,
            proportional_gain_per_c=0.2,
            minimum_command=0.15,
            maximum_command=0.85,
        )
    )

    assert controller.command(-100.0).value == pytest.approx(0.15)
    assert controller.command(100.0).value == pytest.approx(0.85)
    assert controller.command(7.0).value == pytest.approx(0.6)
