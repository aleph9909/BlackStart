import math

from services.simulator import SimulationConfig, run_simulation


def test_identical_initial_state_and_inputs_are_deterministic() -> None:
    config = SimulationConfig(steps=120, dt_s=1.0, heat_load_kw=300.0)

    first = run_simulation(config)
    second = run_simulation(config)

    assert first == second


def test_simulation_exposes_required_phase_zero_signals() -> None:
    samples = run_simulation(SimulationConfig(steps=5))
    final = samples[-1]

    assert final.sim_time_s == 5.0
    assert final.heat_load_kw == 300.0
    assert 0.0 <= final.pump_command <= 1.0
    assert final.water_flow_kg_s >= 0.0
    assert math.isfinite(final.supply_temperature_c)
    assert math.isfinite(final.return_temperature_c)
    assert final.cooling_power_kw >= 0.0
