"""Reproduce Phase 10 with real scan, OPC UA acquisition, policy and durable audit."""

import asyncio
import json
import os
import subprocess
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from sqlite3 import IntegrityError
from typing import Literal
from uuid import UUID, uuid4

from packages.edge.gateway import EdgeGateway
from packages.edge.modbus_source import ModbusConfig
from packages.edge.models import EdgeQuality, SourceProtocol
from packages.edge.opcua_source import OpcUaConfig
from packages.operations.models import Action, Mode, Status, Submission, encode
from packages.physics import ChilledWaterPlant
from packages.protocols.identity import SIMULATION_EPOCH
from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from services.ai_investigator.agent import investigate
from services.ai_investigator.forecast import Forecasts
from services.ai_investigator.models import Observation, Report, Window
from services.ai_investigator.provider import Call, Script, ScriptedProvider, Turn
from services.ai_investigator.tools import Tools
from services.industrial_protocols.runtime import IndustrialSimulation
from services.operations.gateway import Gateway
from services.operations.ledger import Ledger
from services.operations.proposals import Investigation, load_investigation, recommend
from services.operations.state import APPLIED, SUPPLY, reference
from services.telemetry_pipeline.development import free_port


class DemoHistory:
    """In-memory reception of actual edge records for the isolated Phase 10 scenario."""

    def __init__(self, rows: list[Observation]) -> None:
        self.rows = rows

    async def observations(
        self,
        window: Window,
        name: str,
        source: SourceProtocol,
        limit: int,
        mode: Literal["latest", "earliest", "recent"],
    ) -> tuple[list[Observation], bool]:
        rows = [
            row
            for row in sorted(self.rows, key=lambda item: item.observed_timestamp)
            if row.canonical_name == name
            and row.source_protocol is source
            and window.start <= row.observed_timestamp < window.end
            and str(window.source_run_id) == row.source_run_id
        ]
        return (rows[:limit] if mode == "earliest" else rows[-limit:]), len(rows) > limit


async def investigate_setpoint(
    simulation: IndustrialSimulation, output: Path
) -> tuple[Investigation, UUID, int, int]:
    runtime = simulation.runtime
    ua_port, mb_port = free_port(), free_port()
    while mb_port == ua_port:
        mb_port = free_port()
    endpoint = f"opc.tcp://127.0.0.1:{ua_port}/blackstart/"
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(OpcUaServer(runtime, endpoint, allow_requests=False))
        await stack.enter_async_context(ModbusServer(runtime, port=mb_port, allow_requests=False))
        edge = await stack.enter_async_context(
            EdgeGateway(
                opcua=OpcUaConfig(endpoint, publishing_interval_ms=20),
                modbus=ModbusConfig(port=mb_port, polling_interval_s=0.05),
                buffer_capacity=128,
            )
        )
        run = UUID(edge.source_run_id)
        rows: list[Observation] = []
        async with asyncio.timeout(15):
            while {row.canonical_name for row in rows} != {SUPPLY, APPLIED, "pump.p101.flow"}:
                item = await edge.next_record()
                if item.source_protocol is not SourceProtocol.OPC_UA or (
                    item.quality is not EdgeQuality.GOOD
                    or item.canonical_name
                    not in {
                        SUPPLY,
                        APPLIED,
                        "pump.p101.flow",
                    }
                ):
                    continue
                rows.append(
                    Observation(
                        event_id=item.event_id,
                        canonical_name=item.canonical_name,
                        value=item.value,
                        engineering_unit=item.engineering_unit,
                        classification=item.classification,
                        data_type=item.data_type.value,
                        quality=item.quality,
                        source_protocol=item.source_protocol,
                        source_endpoint=item.source_endpoint,
                        source_run_id=str(run),
                        source_generation=item.metadata.generation,
                        source_timestamp=item.source_timestamp,
                        observed_timestamp=item.observed_timestamp,
                        ingested_at=item.observed_timestamp,
                        mqtt_marked_published_at=None,
                        source_clock=item.metadata.clock.value,
                        simulation_time_s=(
                            (item.source_timestamp - SIMULATION_EPOCH).total_seconds()
                            if item.source_timestamp is not None
                            else None
                        ),
                        age_at_window_end_s=0,
                        freshness="recently_observed",
                        value_status="reported",
                    )
                )

        def build() -> Script:
            async def step(results: list[tuple[str, dict[str, object]]]) -> Turn:
                if not results:
                    return Turn(
                        calls=(
                            Call(
                                "read",
                                "query_observations",
                                encode(
                                    {
                                        "tags": [SUPPLY, APPLIED, "pump.p101.flow"],
                                        "sources": ["OPC_UA"],
                                        "rows_per_series": 1,
                                        "mode": "latest",
                                    }
                                ),
                            ),
                        )
                    )
                items = results[0][1]["evidence"]
                assert isinstance(items, list) and len(items) == 3
                report = Report.model_validate(
                    {
                        "observed_facts": [
                            {
                                "text": (
                                    f"{item['data']['canonical_name']} = {item['data']['value']}"
                                ),
                                "evidence": [item["evidence_id"]],
                            }
                            for item in items
                        ],
                        "event_timeline": [],
                        "hypotheses": [],
                        "counterfactual_results": [],
                        "likely_explanation": None,
                        "uncertainty": "Single acquisition window",
                        "suggested_next_checks": [],
                        "limitations": ["Observation supports a proposal only."],
                    }
                )
                return Turn(report=report.model_dump_json())

            return step

        now = datetime.now(UTC)
        outcome = await investigate(
            "What setpoint and supply temperature are observed in the simulated plant?",
            ScriptedProvider(build),
            Tools(
                Window(start=now - timedelta(minutes=1), end=now, source_run_id=run),
                DemoHistory(rows),
                Forecasts(),
            ),
            output,
        )
        if outcome.report is None:
            raise RuntimeError(outcome.error)
        investigation = load_investigation(outcome.directory, UUID(outcome.directory.name))
    return investigation, run, ua_port, mb_port


async def scripted_proposal(
    investigation: Investigation,
    action: Action,
    value: float | bool,
) -> Submission:
    setpoint = action == Action.SET_CHWS_SETPOINT
    data = {
        "recommendation": {
            "action": action,
            "target": "control.chws.setpoint" if setpoint else "request.run",
            "value": value,
            "unit": "°C" if setpoint else "1",
            "explanation": "Consider the requested supervisory change in the simulation.",
            "evidence_ids": list(investigation.evidence)[:3],
        }
    }

    def build() -> Script:
        async def step(results: list[tuple[str, dict[str, object]]]) -> Turn:
            assert not results
            return Turn(report=encode(data))

        return step

    result = await recommend(investigation, ScriptedProvider(build), f"Consider {action} {value}")
    assert result is not None
    return result


async def demonstrate(output: Path) -> Path:
    directory = output / "demo" / str(uuid4())
    directory.mkdir(parents=True, mode=0o700)
    runtime = ProtocolRuntime()
    simulation = IndustrialSimulation(runtime)
    ledger = Ledger(directory / "ledger")
    gateway = Gateway(simulation, ledger, None)
    cases: dict[str, object] = {}

    def advance(scans: int = 1) -> None:
        for _ in range(scans):
            gateway.observe(simulation.step())

    def approval(action_id: str, fingerprint: str) -> None:
        assert gateway.approve(action_id, fingerprint) is Status.APPROVED

    try:
        runtime.write({"request.run": True})
        advance(600)
        initial = gateway.observer.current()
        assert initial is not None and initial.stable and initial.applied_c == 7.0
        investigation, run, ua_port, mb_port = await investigate_setpoint(
            simulation, directory / "investigation"
        )
        # Refresh the authoritative scan, independently of evidence and infrastructure.
        advance()
        gateway.bind_source(run)

        async def proposal(action: Action, value: float | bool) -> tuple[str, str]:
            submission = await scripted_proposal(investigation, action, value)
            record = gateway.register(submission, investigation)
            return str(record.proposal_id), record.digest

        evidence_ports = [ua_port, mb_port]
        for name, value in (
            ("outside_envelope", 15.0),
            ("oversized_step", 8.0),
            ("default_proposal_only", 7.4),
        ):
            identity, _ = await proposal(Action.SET_CHWS_SETPOINT, value)
            revision = runtime.request_revision()
            assert gateway.submit_authorized_action(identity) is Status.DENIED
            assert runtime.request_revision() == revision
            cases[name] = identity

        valid, _ = await proposal(Action.SET_CHWS_SETPOINT, 7.5)
        gateway.set_mode(Mode.BOUNDED_AUTO)
        assert gateway.submit_authorized_action(valid) is Status.SUBMITTED
        assert gateway.observer.current() is not None
        assert runtime.snapshot()[APPLIED].value == 7.0
        advance()
        assert runtime.snapshot()[APPLIED].value == 7.5
        assert ledger.action(valid)["status"] == Status.SUBMITTED
        advance(450)
        applied = gateway.observer.current()
        assert applied is not None and abs(applied.supply_c - 7.5) <= 0.15
        assert ledger.action(valid)["status"] == Status.OBSERVED_APPLIED
        cases["setpoint"] = valid

        stale, _ = await proposal(Action.SET_CHWS_SETPOINT, 7.9)
        runtime.write({"control.chws.setpoint": 7.5})
        assert gateway.submit_authorized_action(stale) is Status.DENIED
        cases["stale_external_revision"] = stale

        stop, stop_digest = await proposal(Action.STOP_PLANT, False)
        revision = runtime.request_revision()
        assert gateway.submit_authorized_action(stop) is Status.AWAITING_APPROVAL
        assert runtime.request_revision() == revision
        approval(stop, stop_digest)
        assert gateway.submit_authorized_action(stop) is Status.SUBMITTED
        assert gateway.submit_authorized_action(stop) is Status.SUBMITTED
        assert runtime.request_revision() == revision + 1
        advance(20)
        assert ledger.action(stop)["status"] == Status.OBSERVED_APPLIED
        cases["approved_stop_and_replay"] = stop

        start, start_digest = await proposal(Action.START_PLANT, True)
        approval(start, start_digest)
        assert gateway.submit_authorized_action(start) is Status.SUBMITTED
        advance(600)
        assert ledger.action(start)["status"] == Status.OBSERVED_APPLIED
        cases["approved_start"] = start

        # A separate owner proves a new automatic attempt in a new operating session.
        # The earlier bounded action used real time, so no clock is advanced artificially.
        fault_runtime = ProtocolRuntime()
        fault_sim = IndustrialSimulation(fault_runtime)
        gateway = Gateway(fault_sim, ledger, None)
        runtime, simulation = fault_runtime, fault_sim
        runtime.write({"request.run": True})
        advance(600)
        investigation, run, ua_port, mb_port = await investigate_setpoint(
            simulation, directory / "investigation"
        )
        evidence_ports.extend((ua_port, mb_port))
        advance()
        gateway.bind_source(run)
        gateway.set_mode(Mode.BOUNDED_AUTO)

        fault, _ = await proposal(Action.SET_CHWS_SETPOINT, 7.5)
        assert gateway.submit_authorized_action(fault) is Status.SUBMITTED
        baseline = simulation.plant
        loop = baseline.config.hydraulic_loop
        simulation.plant = ChilledWaterPlant(
            replace(
                baseline.config,
                hydraulic_loop=replace(
                    loop,
                    system_resistance_s2_m5=loop.system_resistance_s2_m5 * 100,
                ),
            )
        )
        advance()
        tripped = gateway.observer.current()
        assert tripped is not None and tripped.flow_interlock and tripped.chiller == "FAULTED"
        assert tripped.chiller_command == 0
        assert ledger.action(fault)["status"] == Status.NOT_ACHIEVED
        simulation.plant = baseline
        advance(20)
        recovered = gateway.observer.current()
        assert recovered is not None and recovered.chiller == "FAULTED"
        cases["fault_dominates_accepted_adjustment"] = fault
        cases["latched_scan_after_clearing_restriction"] = reference(recovered)

        # Interrupt acknowledgement persistence after a real accepted write.
        runtime = ProtocolRuntime()
        simulation = IndustrialSimulation(runtime)
        gateway = Gateway(simulation, ledger, None)
        advance()
        investigation, run, ua_port, mb_port = await investigate_setpoint(
            simulation, directory / "investigation"
        )
        evidence_ports.extend((ua_port, mb_port))
        advance()
        gateway.bind_source(run)
        gateway.set_mode(Mode.APPROVAL_ONLY)
        crash, crash_digest = await proposal(Action.START_PLANT, True)
        approval(crash, crash_digest)
        ledger.db.execute(
            """CREATE TEMP TRIGGER simulate_lost_ack BEFORE UPDATE ON actions
               WHEN NEW.status IN ('SUBMITTED', 'UNKNOWN')
               BEGIN SELECT RAISE(ABORT, 'simulated lost acknowledgement');
               END"""
        )
        try:
            gateway.submit_authorized_action(crash)
        except IntegrityError:
            assert runtime.snapshot()["request.run"].value is True
            assert ledger.action(crash)["status"] == Status.EXECUTING
        else:
            raise AssertionError("the demonstration did not interrupt acknowledgement")
        ledger.close()
        ledger = Ledger(directory / "ledger")
        runtime = ProtocolRuntime()
        gateway = Gateway(IndustrialSimulation(runtime), ledger, run)
        assert gateway.submit_authorized_action(crash) is Status.UNKNOWN
        assert runtime.request_revision() == 0 and runtime.snapshot()["request.run"].value is False
        cases["unknown_after_restart"] = crash

        for port in evidence_ports:
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
            except ConnectionRefusedError:
                continue
            writer.close()
            await writer.wait_closed()
            raise AssertionError("owned listener remained open")
        cases["owned_listeners_closed"] = True
        audit = ledger.audit()
    finally:
        ledger.close()

    code_revision = (
        os.getenv("GITHUB_SHA")
        or subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    )
    manifest = {
        "schema_version": 1,
        "repository_revision": code_revision,
        "policy": gateway.limits.digest,
        "policy_version": gateway.limits.version,
        "scenario": "phase10-acceptance",
        "investigations": {
            item.name: json.loads((item / "manifest.json").read_text())["investigation_id"]
            for item in (directory / "investigation").iterdir()
        },
    }
    for name, payload in (("manifest", manifest), ("acceptance", cases)):
        (directory / f"{name}.json").write_text(json.dumps(payload, indent=2) + "\n")
    for name, events in {
        "audit": audit,
        "proposals": [item for item in audit if item["event"] == "PROPOSED"],
        "policy_decisions": [item for item in audit if item["event"] == "POLICY_DECISION"],
        "approvals": [item for item in audit if item["event"] == "APPROVED"],
        "executions": [
            item
            for item in audit
            if item["event"]
            in {
                "AUTHORIZED",
                "EXECUTING",
                "SUBMITTED",
                "CONTROLLER_APPLIED",
                "OBSERVED_APPLIED",
                "NOT_ACHIEVED",
                "UNKNOWN",
            }
        ],
        "observations": [item for item in audit if item["event"] == "OBSERVATION"],
    }.items():
        (directory / f"{name}.jsonl").write_text("".join(encode(item) + "\n" for item in events))
    (directory / "audit_report.md").write_text(
        "# Phase 10 acceptance\n\n"
        f"The stable simulation moved from {initial.supply_c:.3f} to "
        f"{applied.supply_c:.3f} °C after the 7.0 to 7.5 °C request.\n\n"
        + "".join(
            f"- {name} · {result}\n" for name, result in cases.items() if isinstance(result, str)
        )
    )
    return directory
