"""Phase 7 acceptance crosses real protocol, sink and observability boundaries."""

import asyncio
import json
import os
from pathlib import Path

import pytest

from services.fault_lab.__main__ import run
from services.fault_lab.experiment import Experiment
from services.fault_lab.network import NetworkLab
from services.fault_lab.scenario import load
from services.observability.development import grafana_bin, prometheus_bin
from services.telemetry_pipeline.development import mosquitto_bin, postgres_bin


def require(*binaries, observability=False):
    key = (
        "BLACKSTART_REQUIRE_OBSERVABILITY_TESTS"
        if observability
        else "BLACKSTART_REQUIRE_TELEMETRY_TESTS"
    )
    for binary in binaries:
        try:
            binary()
        except RuntimeError as exc:
            if os.environ.get(key) == "1":
                pytest.fail(str(exc))
            pytest.skip(str(exc))


@pytest.mark.parametrize("name", ["opcua_disconnect_recover", "modbus_disconnect_recover"])
def test_independent_real_industrial_recovery(name, tmp_path):
    assert run(name, 42, tmp_path) == 0
    (trace,) = (tmp_path / name).glob("*/observed_trace.jsonl")
    evidence = [json.loads(line) for line in trace.read_text().splitlines()]
    (trace_data,) = [r for r in evidence if r.get("evidence") == "industrial_recovery"]
    assert trace_data["generation"] > trace_data["previous_generation"]
    assert trace_data["recovered_event_id"] != trace_data["unaffected_event_id"]
    assert {"evidence": "modbus_functions", "received": [2, 4]} in evidence


@pytest.mark.parametrize("name", ["chws_dropout_history", "mqtt_outage_replay"])
def test_real_postgres_and_mqtt_fault_evidence(name, tmp_path):
    require(postgres_bin, mosquitto_bin)
    assert run(name, 42, tmp_path) == 0
    (results,) = (tmp_path / name).glob("*/assertions.json")
    assert all(r["passed"] for r in json.loads(results.read_text()))


def test_full_stack_and_dashboard_evidence(tmp_path):
    require(postgres_bin, mosquitto_bin, grafana_bin, prometheus_bin, observability=True)
    # The existing required-infrastructure workflow uploads this evidence directory.
    ci = os.environ.get("BLACKSTART_REQUIRE_OBSERVABILITY_TESTS") == "1"
    output = Path("artifacts/observability/fault-lab") if ci else tmp_path
    assert run("full_stack", 42, output, screenshots=ci) == 0
    if ci:
        assert len(list((output / "full_stack").glob("*/grafana/*.png"))) >= 4


@pytest.mark.parametrize("name", ["opcua_disconnect_recover", "mqtt_outage_replay"])
def test_cancellation_closes_owned_listeners_and_processes(name, tmp_path):
    if name == "mqtt_outage_replay":
        require(postgres_bin, mosquitto_bin)

    async def check():
        experiment = Experiment(load(name)[0], 1)
        lab = NetworkLab(experiment, tmp_path)
        task = asyncio.create_task(lab.run())
        async with asyncio.timeout(10):
            while lab.origin == 0:
                if task.done():
                    task.result()
                await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        ports = [lab.modbus_port, int(lab.endpoint.split(":")[2].split("/")[0])]
        if name == "mqtt_outage_replay":
            for process in (lab.postgres, lab.broker):
                assert process is not None and process.process is not None
                assert process.process.returncode is not None
                ports.append(process.port)
        for port in ports:
            with pytest.raises(OSError):
                await asyncio.open_connection("127.0.0.1", port)

    asyncio.run(check())


def test_bounded_publication_drop_retains_the_real_subscription(tmp_path):
    assert run("opcua_publication_drop", 42, tmp_path) == 0
