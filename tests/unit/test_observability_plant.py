"""The visual demo uses established control/physics behavior, including safety."""

from dataclasses import replace

from packages.control.equipment import EquipmentState
from packages.protocols.runtime import ProtocolRuntime
from services.observability.plant import DemonstrationPlant
from services.simulator.controlled import run_controlled_simulation


def test_visual_demonstration_reproduces_phase2_and_then_restarts_safely():
    expected = run_controlled_simulation()
    driver = DemonstrationPlant(ProtocolRuntime())
    actual = tuple(driver.step() for _ in range(len(expected)))
    for observed, original in zip(actual, expected, strict=True):
        assert observed.physical == original.physical
        # ProtocolRuntime consumes reset as one pulse; the direct runner holds its schedule input.
        normalized = replace(
            observed.control, request=replace(observed.control.request, reset=False)
        )
        assert normalized == replace(
            original.control, request=replace(original.control.request, reset=False)
        )
    for _ in range(30):
        sample = driver.step()
        if sample.control.inputs.chiller_command.value > 0:
            assert sample.control.permissives.all_satisfied
    assert sample.control.state.chiller.state == EquipmentState.RUNNING
