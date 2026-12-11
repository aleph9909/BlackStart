"""Workstation API, durable experiment runs and restricted evidence tools."""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from services.ai_investigator.provider import Call, ScriptedProvider, Turn
from services.observability.live import ScanExport
from services.observability.plant import DemonstrationPlant, ProtocolRuntime
from services.operations.ledger import Ledger
from services.operator_ui.app import Settings, create_app
from services.operator_ui.audit import export
from services.operator_ui.provision import starter

HEADER = {"X-BlackStart-UI": "1"}


def configure(root: Path) -> Settings:
    return Settings(
        root / "scan.json",
        root / "jobs",
        root / "approved",
        root / "starter.json",
        root / "audit.sqlite3",
        root / "frontend",
        hosts=("testserver",),
    )


def result(client: TestClient, response) -> dict:
    assert response.status_code == 202, response.text
    identity = response.json()["id"]
    cutoff = time.monotonic() + 30
    while time.monotonic() < cutoff:
        outcome = client.get(f"/api/jobs/{identity}").json()
        if outcome["status"] != "running":
            assert outcome["status"] == "complete", outcome
            return outcome
        time.sleep(0.04)
    raise AssertionError("workstation job timed out")


def test_live_staleness_and_recovery(tmp_path):
    settings = configure(tmp_path)
    runtime = ProtocolRuntime()
    plant = DemonstrationPlant(runtime)
    channel = ScanExport(settings.live)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/ready").status_code == 503
        channel.publish(runtime, plant.step())
        live = client.get("/api/live").json()
        assert live["connection"] == "live"
        assert live["signals"]["pump.p101.flow"]["value"] == 0
        assert live["signals"]["chiller.ch01.leaving_temperature"]["quality"] == "UNAVAILABLE"
        assert live["signals"]["plant.chw.delta_temperature"]["unit"] == "K"
        live["observed_at"] = (datetime.now(UTC) - timedelta(seconds=30)).isoformat()
        settings.live.write_text(json.dumps(live))
        assert client.get("/api/live").json()["connection"] == "stale"
        assert client.get("/api/ready").status_code == 503
        channel.publish(runtime, plant.step())
        recovered = client.get("/api/live").json()
        assert client.get("/api/ready").status_code == 200
        assert recovered["run_id"] == live["run_id"]
        assert recovered["simulation_time_s"] > live["simulation_time_s"]


def test_request_boundaries_and_operations_export(tmp_path):
    settings = configure(tmp_path)
    owner = Ledger(tmp_path / "owner")
    try:
        owner.event(None, "TEST_EVIDENCE", {"outcome": "observed"}, datetime.now(UTC))
        export(tmp_path / "owner" / "operations.sqlite3", settings.operations)
        with TestClient(create_app(settings)) as client:
            assert client.get("/api/operations").json()["audit"][0]["event"] == "TEST_EVIDENCE"
            assert client.post("/api/operations", json={}, headers=HEADER).status_code == 405
            assert (
                client.post("/api/operations/approve", json={}, headers=HEADER).status_code == 404
            )
            assert (
                client.post("/api/faults", json={"scenario": "baseline_normal"}).status_code == 403
            )
            assert (
                client.post(
                    "/api/faults", json={"scenario": "../etc/passwd"}, headers=HEADER
                ).status_code
                == 422
            )
            assert client.get("/api/config", headers={"Host": "example.com"}).status_code == 400
            assert client.get("/api/history", params={"tag": "invalid"}).status_code == 404
            assert (
                client.get(
                    "/api/history", params={"tag": "pump.p101.flow", "minutes": 61}
                ).status_code
                == 422
            )
    finally:
        owner.close()


def test_real_fault_twin_and_persistent_exports(tmp_path):
    settings = configure(tmp_path)
    starter(settings.starter)
    with TestClient(create_app(settings)) as client:
        checkpoints = client.get("/api/checkpoints").json()
        assert checkpoints[0]["origin"].startswith("Detached")
        forecast = {
            "checkpoint_id": checkpoints[0]["id"],
            "horizon_s": 120,
            "kind": "resistance_factor",
            "value": 1.3,
        }
        assert (
            client.post(
                "/api/twins", headers=HEADER, json={**forecast, "checkpoint_id": str(uuid4())}
            ).status_code
            == 422
        )
        twin = result(client, client.post("/api/twins", headers=HEADER, json=forecast))
        original, changed = (twin["traces"][key] for key in ("baseline", "alternative"))
        assert len(original) == len(changed) == 120
        assert original[-1]["time_s"] == changed[-1]["time_s"]
        assert changed[-1]["flow_kg_s"] < original[-1]["flow_kg_s"]
        fault = result(
            client,
            client.post(
                "/api/faults", headers=HEADER, json={"scenario": "hydraulic_restriction_trip"}
            ),
        )
        assert fault["outcome"] == "PASS"
        assert any(row["chiller_state"] == "FAULTED" for row in fault["trace"])
        assert client.get("/api/checkpoints").json() == checkpoints
    with TestClient(create_app(settings)) as restarted:
        download = restarted.get(f"/api/jobs/{twin['id']}/files/comparison.csv")
        assert download.status_code == 200 and "baseline" in download.text
        assert "attachment" in download.headers["content-disposition"]
        assert restarted.get(f"/api/jobs/{fault['id']}/files/report.md").status_code == 200
        assert restarted.get(f"/api/jobs/{fault['id']}/files/job.json").status_code == 404


def test_investigator_uses_scripted_provider_and_validated_evidence(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def script():
        async def step(outputs):
            if not outputs:
                return Turn((Call("flow", "list_plant_tags", '{"prefix":"pump.p101.flow"}'),))
            assert outputs[0][1]["status"] == "ok"
            return Turn(
                (),
                json.dumps(
                    {
                        "observed_facts": [],
                        "event_timeline": [],
                        "hypotheses": [],
                        "counterfactual_results": [],
                        "likely_explanation": {
                            "text": "Mass flow is measured in kg/s.",
                            "evidence": ["E1"],
                        },
                        "uncertainty": "No process observations were requested.",
                        "suggested_next_checks": [],
                        "limitations": [],
                    }
                ),
            )

        return step

    body = {"question": "What are the canonical pump flow units?"}
    settings = configure(tmp_path)
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/investigations", headers=HEADER, json=body).status_code == 503
    with TestClient(create_app(settings, ScriptedProvider(script))) as client:
        job = result(client, client.post("/api/investigations", headers=HEADER, json=body))
        assert job["outcome"] == "validated"
        assert job["evidence"][0]["data"]["unit"] == "kg/s"
        assert client.get(f"/api/jobs/{job['id']}/files/evidence.jsonl").status_code == 200
