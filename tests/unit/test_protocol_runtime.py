"""Canonical types, atomic requests, immutable snapshots and deterministic scans."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from packages.control import PlantControlRequest
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import TAGS, Access, Quality, Timing, registry
from services.industrial_protocols.runtime import IndustrialSimulation
from services.simulator.controlled import ControlChange, run_controlled_simulation
from services.simulator.runner import SimulationConfig


def test_duplicate_tags_rejected_and_registry_immutable():
    definition = next(iter(TAGS.values()))
    with pytest.raises(ValueError, match="duplicate"):
        registry([definition, definition])
    with pytest.raises(TypeError):
        TAGS["new"] = definition


def test_initial_quality_reset_pulse_and_unknown_readonly_restrictions():
    runtime = ProtocolRuntime()
    snapshot = runtime.snapshot()
    assert set(snapshot) == set(TAGS)
    for name, d in TAGS.items():
        assert snapshot[name].quality == (
            Quality.GOOD if d.access == Access.READ_WRITE else Quality.UNAVAILABLE
        )
    with pytest.raises(KeyError):
        runtime.write({"unknown": 0.0})
    with pytest.raises(PermissionError):
        runtime.write({"plant.chws.temperature": 4.0})
    runtime.write({"request.reset": True})
    assert runtime.take_request().reset is True
    assert runtime.take_request().reset is False


def test_multi_write_validates_before_committing_and_snapshots_are_immutable():
    runtime = ProtocolRuntime()
    before = runtime.snapshot()
    with pytest.raises(ValueError):
        runtime.write({"request.run": True, "pump.p101.manual_request": 101.0})
    assert runtime.snapshot() == before
    runtime.write({"request.run": True, "request.mode": "MANUAL"})
    assert before["request.run"].value is False
    assert runtime.snapshot()["request.run"].value is True
    with pytest.raises(TypeError):
        runtime.snapshot()["request.run"] = before["request.run"]


@pytest.mark.parametrize(
    "name,bad",
    [
        ("request.run", 1),
        ("request.mode", True),
        ("request.mode", "LOCAL"),
        ("control.chws.setpoint", 3.99),
        ("control.chws.setpoint", float("inf")),
        ("pump.p101.manual_request", 100),
        ("chiller.ch01.manual_request", -1.0),
    ],
)
def test_canonical_boundary_rejects_invalid_external_values(name, bad):
    runtime = ProtocolRuntime()
    with pytest.raises((TypeError, ValueError)):
        runtime.write({name: bad})
    assert runtime.take_request() == PlantControlRequest()


def test_concurrent_multi_writes_and_reads_never_expose_partial_requests():
    runtime = ProtocolRuntime()

    def writer(flag):
        for _ in range(100):
            runtime.write({"request.run": flag, "request.reset": flag})
            snapshot = runtime.snapshot()
            assert snapshot["request.run"].value == snapshot["request.reset"].value

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(writer, [True, False, True, False]))


def test_live_step_matches_phase2_exactly_and_uses_simulation_timestamps():
    runtime = ProtocolRuntime()
    cfg = SimulationConfig(steps=40, dt_s=0.5)
    live = IndustrialSimulation(runtime, cfg)
    runtime.write({"request.run": True})
    samples = tuple(live.step() for _ in range(cfg.steps))
    reference = run_controlled_simulation(
        cfg,
        schedule=(ControlChange(0, PlantControlRequest(run=True), cfg.heat_load_w),),
    )
    assert samples == reference
    snapshot = runtime.snapshot()
    assert set(snapshot) == set(TAGS)
    for name, value in snapshot.items():
        timing = TAGS[name].timing
        assert value.simulation_time_s == (
            0 if timing == Timing.REQUEST else (20 if timing == Timing.END else 19.5)
        )


def test_live_preflight_checks_every_possible_future_manual_speed():
    with pytest.raises(ValueError, match="full-speed"):
        IndustrialSimulation(ProtocolRuntime(), SimulationConfig(dt_s=13))
