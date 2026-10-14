import math
from dataclasses import replace

import pytest

from packages.control.pid import ControlDirection, PIDConfig, PIDController, PIDState
from packages.domain import ChillerCommand, PlantInputs, PlantState, PumpCommand
from packages.physics import ChilledWaterPlant


def test_proportional_and_integral_terms_and_reset() -> None:
    pid = PIDController(PIDConfig(kp=0.1, ki=0.02, bias=0))
    state, obs = pid.step(PIDState(), 7, 9, dt_s=1)
    assert (obs.error, obs.p_term, obs.i_term, obs.output) == pytest.approx((2, 0.2, 0.04, 0.24))
    state, obs = pid.step(state, 7, 9, dt_s=1)
    assert obs.i_term == pytest.approx(0.08)
    assert pid.reset() == PIDState()


def test_derivative_on_measurement_has_no_setpoint_kick_and_explicit_direction() -> None:
    pid = PIDController(PIDConfig(kp=0, ki=0, kd=0.1, bias=0.5))
    state, first = pid.step(PIDState(), 7, 9, dt_s=1)
    state, unchanged = pid.step(state, 8, 9, dt_s=1)
    _, moved = pid.step(state, 8, 10, dt_s=1)
    assert first.d_term == unchanged.d_term == 0
    assert moved.d_term == pytest.approx(0.1)
    reverse = PIDController(PIDConfig(kp=0.1, ki=0, direction=ControlDirection.SP_MINUS_PV))
    assert reverse.step(PIDState(), 7, 9, dt_s=1)[1].error == -2


@pytest.mark.parametrize("pv,expected,saturation", [(100, 1, "HIGH"), (-100, 0, "LOW")])
def test_anti_windup_at_both_limits_and_recovery(
    pv: float, expected: float, saturation: str
) -> None:
    pid = PIDController()
    state = PIDState()
    for _ in range(10000):
        state, obs = pid.step(state, 7, pv, dt_s=1)
    assert obs.output == expected and obs.saturation == saturation
    assert state.integral == 0
    _, recovered = pid.step(state, 7, 7, dt_s=1)
    assert recovered.output == 0.6


def test_integrator_can_unwind_from_saturation() -> None:
    pid = PIDController(PIDConfig(kp=0, ki=0.01))
    state, _ = pid.step(PIDState(integral=1), 7, 6, dt_s=1)
    assert state.integral == pytest.approx(0.99)


def test_tracking_preserves_manual_output_and_is_repeatable() -> None:
    pid = PIDController()
    args = dict(dt_s=1, track_output=0.65)
    first = pid.step(PIDState(), 7, 9, **args)
    assert first == pid.step(PIDState(), 7, 9, **args)
    assert first[1].output == pytest.approx(0.65)
    with pytest.raises(ValueError):
        pid.step(PIDState(), 7, 9, dt_s=1, track_output=2)


@pytest.mark.parametrize("name", ["kp", "ki", "kd", "sample_time_s"])
@pytest.mark.parametrize("bad", [-1, math.nan, math.inf])
def test_invalid_pid_config(name: str, bad: float) -> None:
    with pytest.raises(ValueError):
        replace(PIDConfig(), **{name: bad})


@pytest.mark.parametrize("bad", [0, -0.1, math.nan, math.inf, 0.5])
def test_sample_time_must_be_positive_finite_and_match_configuration(bad: float) -> None:
    with pytest.raises(ValueError):
        PIDController().step(PIDState(), 7, 9, dt_s=bad)


def test_invalid_bounds_inputs_and_state() -> None:
    for kwargs in ({"output_min": 1}, {"bias": 2}, {"output_max": math.inf}):
        with pytest.raises(ValueError):
            PIDConfig(**kwargs)
    with pytest.raises(TypeError):
        PIDConfig(direction="cooling")
    for pv in (math.nan, math.inf):
        with pytest.raises(ValueError):
            PIDController().step(PIDState(), 7, pv, dt_s=1)
    with pytest.raises(ValueError):
        PIDState(integral=math.inf)


def fixed_pump_run(dt: float, overloaded: bool = False) -> list[tuple[float, float, float, float]]:
    plant, state = ChilledWaterPlant(), PlantState(282.15, 286.15)
    pid, memory = PIDController(PIDConfig(sample_time_s=dt)), PIDState()
    result = []
    for index in range(round((1800 if overloaded else 1000) / dt)):
        time = index * dt
        load = (800000 if overloaded else 400000) if 400 <= time < 700 else 300000
        memory, obs = pid.step(memory, 280.15, state.supply_temperature_k, dt_s=dt)
        transition = plant.step(
            state, PlantInputs(load, PumpCommand(0.8), ChillerCommand(obs.output)), dt
        )
        state = transition.next_state
        result.append(
            (
                state.supply_temperature_k,
                state.return_temperature_k,
                obs.output,
                transition.observations.chiller.cooling_power_w,
            )
        )
    return result


@pytest.mark.parametrize("dt", [0.25, 0.5, 1, 2])
def test_fixed_pump_pid_setpoint_load_step_and_recovery(dt: float) -> None:
    samples = fixed_pump_run(dt)
    baseline, disturbed, recovered = [samples[round(t / dt) - 1] for t in (400, 480, 700)]
    assert abs(baseline[0] - 280.15) < 0.06
    assert disturbed[0] > baseline[0]
    assert disturbed[1] > baseline[1]
    assert disturbed[2] > baseline[2]
    assert abs(recovered[0] - 280.15) < 0.06
    assert abs(samples[-1][0] - 280.15) < 0.06
    assert all(0 <= s[2] <= 1 and math.isfinite(s[0]) for s in samples)
    assert samples == fixed_pump_run(dt)


def test_overload_stays_physics_limited_and_recovers_after_saturation() -> None:
    samples = fixed_pump_run(1, overloaded=True)
    assert max(s[2] for s in samples[400:700]) == 1
    assert all(s[3] <= 500000 for s in samples)
    assert samples[-1][0] < samples[699][0]
    assert abs(samples[-1][0] - 280.15) < 0.7
