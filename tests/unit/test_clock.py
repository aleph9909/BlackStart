import pytest

from packages.domain import FixedStepClock


def test_simulation_time_advances_deterministically() -> None:
    clock = FixedStepClock(step_s=0.5)

    assert clock.now_s == 0.0
    assert [clock.advance(), clock.advance(), clock.advance()] == [0.5, 1.0, 1.5]
    assert clock.now_s == 1.5


@pytest.mark.parametrize("step_s", [0.0, -1.0, float("inf")])
def test_clock_rejects_invalid_step(step_s: float) -> None:
    with pytest.raises(ValueError):
        FixedStepClock(step_s=step_s)
