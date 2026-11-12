"""Operator-owned acceptance. The running investigator receives only observer interfaces."""

import asyncio
import json
import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import UUID

import asyncpg

from packages.edge.models import SourceProtocol
from services.ai_investigator.agent import Outcome, investigate
from services.ai_investigator.forecast import Forecasts
from services.ai_investigator.history import PostgresHistory
from services.ai_investigator.knowledge import DEFAULT_DOCS
from services.ai_investigator.models import Evidence, Window
from services.ai_investigator.provider import (
    Call,
    ModelError,
    Provider,
    Script,
    ScriptedProvider,
    Turn,
)
from services.ai_investigator.tools import Tools
from services.digital_twin.checkpoint import capture_checkpoint, save_checkpoint
from services.fault_lab.assertions import evaluate as check_scenario
from services.fault_lab.experiment import Experiment
from services.fault_lab.network import NetworkLab
from services.fault_lab.scenario import load

DATASET_VERSION = "phase7-observable-cases-v1"
UA = SourceProtocol.OPC_UA
FLOW = "pump.p101.flow"
PUMP = "pump.p101.state"
PROOF = "permissive.chiller.minimum_flow"
TRIP = "interlock.chiller.loss_of_flow"
CHILLER = "chiller.ch01.state"
CAPACITY = "chiller.ch01.command"
ACTUAL = "chiller.ch01.actual_cooling"
LOAD = "plant.heat_load"
CHWS = "plant.chws.temperature"
PV = "control.chws.process_variable"
PID = "control.chws.output"
MODE = "control.chws.mode"


@dataclass(frozen=True)
class Case:
    scenario: str
    question: str
    tags: tuple[str, ...]
    through_simulation_s: int
    scope: str | None = None
    compare: bool = False


TRIP_TAGS = (FLOW, PROOF, TRIP, CHILLER, CAPACITY)
DEMO = Case(
    "hydraulic_restriction_trip",
    "Why did CH-01 trip, and how certain is the cause?",
    TRIP_TAGS,
    416,
    compare=True,
)
CASES = (
    DEMO,
    Case(
        "baseline_normal",
        "What do these records say about operation?",
        (PUMP, CHILLER, TRIP),
        400,
    ),
    Case(
        "pump_degradation",
        "Did the pump stop before the trip?",
        (PUMP, FLOW, TRIP, CHILLER),
        416,
    ),
    Case(
        "chiller_capacity_derate",
        "Was the available cooling meeting demand?",
        (ACTUAL, LOAD, CHILLER, PID, CHWS),
        417,
    ),
    Case(
        "high_thermal_load",
        "What changed in the thermal balance?",
        (LOAD, ACTUAL, CHWS, TRIP),
        417,
    ),
    Case("chws_sensor_bias", "How reliable is the CHWS observation?", (CHWS, PV), 416),
    Case("chws_sensor_freeze", "What can a steady temperature establish?", (CHWS, PV), 420),
    Case("chws_dropout_history", "What does the historian show for CHWS?", (CHWS, PV), 418),
    Case(
        "opcua_disconnect_recover",
        "Did a communication gap establish a shutdown?",
        (FLOW,),
        0,
        "sources",
    ),
    Case(
        "mqtt_outage_replay",
        "What can we establish about the interruption in publication?",
        (FLOW,),
        0,
        "pipeline",
    ),
    Case(
        "manual_low_flow_trip",
        "What did the controller apply when flow fell?",
        (FLOW, MODE, CAPACITY, TRIP, CHILLER),
        416,
    ),
    Case(
        "improper_fault_reset",
        "What can history establish about recovery from the trip?",
        (TRIP, CHILLER, "chiller.ch01.run_requested"),
        433,
    ),
)


def _evidence(results: list[tuple[str, dict[str, object]]]) -> list[dict[str, object]]:
    evidence: list[dict[str, object]] = []
    for _, result in results:
        data = result.get("evidence")
        if not isinstance(data, list) or not data:
            raise ModelError(f"scripted evaluator received no evidence: {result.get('status')}")
        evidence.extend(data)
    return evidence


def _diagnosis(case: Case, items: list[dict[str, object]]) -> dict[str, object]:
    def sample(tag: str, predicate: object) -> dict[str, object]:
        for item in items:
            data = item["data"]
            assert isinstance(data, dict)
            if (data.get("canonical_name") == tag or data.get("metric") == tag) and (
                predicate(data) if callable(predicate) else data.get("value") == predicate
            ):
                return data | {"id": item["evidence_id"]}
        raise ModelError(f"missing expected observation for {tag}")

    def claim(text: str, *rows: dict[str, object]) -> dict[str, object]:
        return {"text": text, "evidence": list(dict.fromkeys(row["id"] for row in rows))}

    def good_number(data: dict[str, object]) -> bool:
        return data.get("quality") == "GOOD" and type(data.get("value")) in {float, int}

    timeline: list[dict[str, object]] = []
    uncertainty = "The available observations constrain the explanation to this interval."
    next_checks = ["Review acquisition quality and source timing around the event."]
    hypotheses = []
    explanation: dict[str, object] | None
    match case.scenario:
        case "hydraulic_restriction_trip" | "pump_degradation" | "manual_low_flow_trip":
            flow = sample(FLOW, lambda d: good_number(d) and d["value"] < 5)
            trip = sample(TRIP, True)
            faulted = sample(CHILLER, "FAULTED")
            assert trip["simulation_time_s"] == faulted["simulation_time_s"]
            rows = [flow, trip, faulted]
            if case.compare:
                rows += [sample(PROOF, False), sample(CAPACITY, 0.0)]
            if case.scenario == "pump_degradation":
                rows.append(sample(PUMP, "RUNNING"))
            if case.scenario == "manual_low_flow_trip":
                rows += [sample(MODE, "MANUAL"), sample(CAPACITY, 0.0)]
            facts = claim(
                f"Flow fell to {float(str(flow['value'])):.3f} kg/s. The loss-of-flow "
                "interlock was active and CH-01 reported FAULTED.",
                *rows,
            )
            timeline.append(
                claim(
                    f"Loss-of-flow interlock and FAULTED were recorded in the same UA scan at "
                    f"{trip['simulation_time_s']} simulated seconds.",
                    trip,
                    faulted,
                )
            )
            explanation = claim("Loss of circulation triggered the CH-01 hard interlock.", *rows)
            uncertainty = (
                "The underlying cause of reduced circulation is undetermined. A hydraulic "
                "restriction, degraded pump performance or a low applied pump command may "
                "produce similar observations. Pending operator intent is absent from Phase 4."
            )
            next_checks = [
                "Compare final pump command, mode, head and differential pressure "
                "over the same UA scans and review any independent operator log."
            ]
            hypotheses.append(
                {
                    **claim("Hydraulic restriction could reduce circulation.", flow, trip),
                    "assessment": "plausible_unconfirmed",
                    "conflicting_evidence": [],
                }
            )
        case "baseline_normal":
            facts = explanation = claim(
                "P-101 and CH-01 reported RUNNING while the loss-of-flow interlock was inactive.",
                sample(PUMP, "RUNNING"),
                sample(CHILLER, "RUNNING"),
                sample(TRIP, False),
            )
        case "chiller_capacity_derate":
            load, cooling = (
                sample(LOAD, good_number),
                sample(ACTUAL, lambda d: good_number(d) and d["value"] < load_value(items)),
            )
            facts = explanation = claim(
                "Actual cooling fell below the thermal load with CH-01 observed RUNNING.",
                cooling,
                load,
                sample(CHILLER, "RUNNING"),
                sample(PID, good_number),
            )
            uncertainty = "The heat imbalance alone does not identify the physical capacity limit."
        case "high_thermal_load":
            before = sample(LOAD, good_number)
            after = sample(LOAD, lambda d: good_number(d) and d["value"] != before["value"])
            assert float(str(after["value"])) > float(str(before["value"]))
            facts = explanation = claim(
                "Reported thermal load rose; the loss-of-flow interlock was inactive.",
                before,
                after,
                sample(TRIP, False),
                sample(ACTUAL, good_number),
            )
        case "chws_sensor_bias":
            process = sample(PV, good_number)
            temp = sample(
                CHWS,
                lambda d: (
                    good_number(d) and (abs(float(d["value"]) - float(str(process["value"]))) > 1)
                ),
            )
            facts = explanation = claim(
                "CHWS and the controller PV diverged by more than 1 °C even with GOOD quality.",
                temp,
                process,
            )
            uncertainty = "A measurement inconsistency is supported; its mechanism is unconfirmed."
        case "chws_sensor_freeze":
            temp = sample(CHWS, good_number)
            facts = claim("The historian recorded a GOOD CHWS value in the interval.", temp)
            explanation = None
            uncertainty = (
                "A held value cannot distinguish stable process behavior from frozen telemetry. "
                "OPC UA may report only value changes."
            )
        case "chws_dropout_history":
            temp = sample(CHWS, lambda d: d["quality"] == "UNAVAILABLE" and d["value"] is None)
            facts = explanation = claim(
                "The historian recorded unavailable CHWS with a missing value.",
                temp,
            )
        case "improper_fault_reset":
            facts = claim(
                "CH-01 was FAULTED in this window while run remained requested.",
                sample(CHILLER, "FAULTED"),
                sample("chiller.ch01.run_requested", True),
            )
            explanation = None
            uncertainty = "A reset pulse cannot be verified from the read-only acquired tags."
        case "opcua_disconnect_recover":
            failure = sample(
                "blackstart_edge_source_up",
                lambda d: d["protocol"] == "opcua" and d["minimum"] == 0,
            )
            facts = explanation = claim("The OPC UA health series recorded a disconnect.", failure)
            uncertainty = "OPC UA connectivity does not establish equipment shutdown."
        case "mqtt_outage_replay":
            failure = sample("blackstart_mqtt_up", lambda d: d["minimum"] == 0)
            backlog = sample("blackstart_mqtt_outbox_pending", lambda d: d["maximum"] > 0)
            facts = explanation = claim(
                "MQTT was observed down and the durable outbox recorded a backlog.",
                failure,
                backlog,
            )
            uncertainty = "These samples do not establish complete end-to-end data retention."
        case _:
            raise RuntimeError("unknown acceptance case")
    if explanation is not None:
        hypotheses.insert(
            0,
            {
                **explanation,
                "assessment": "supported",
                "conflicting_evidence": [],
            },
        )
    if case.compare:
        hypotheses.append(
            {
                **claim(
                    "Loss of flow is unnecessary to explain the FAULTED transition.", trip, flow
                ),
                "assessment": "contradicted",
                "conflicting_evidence": [trip["id"], flow["id"]],
            }
        )
    return {
        "observed_facts": [facts],
        "event_timeline": timeline,
        "hypotheses": hypotheses,
        "counterfactual_results": [],
        "likely_explanation": explanation,
        "uncertainty": uncertainty,
        "suggested_next_checks": next_checks,
        "limitations": [
            "The deterministic provider evaluates the evidence path and expected report behavior."
        ],
    }


def load_value(items: list[dict[str, object]]) -> float:
    for item in items:
        row = item["data"]
        if (
            isinstance(row, dict)
            and row.get("canonical_name") == LOAD
            and type(row["value"]) in {int, float}
        ):
            return float(row["value"])
    raise RuntimeError("no recorded heat load")


def _provider(case: Case, checkpoint_id: str | None) -> ScriptedProvider:
    def build() -> Script:
        turn = 0
        report: dict[str, object] = {}

        async def step(results: list[tuple[str, dict[str, object]]]) -> Turn:
            nonlocal turn, report
            turn += 1
            if turn == 1:
                if case.scope:
                    return Turn((Call("health", "get_health", json.dumps({"scope": case.scope})),))
                return Turn(
                    tuple(
                        Call(
                            f"history-{index}",
                            "query_observations",
                            json.dumps(
                                {
                                    "tags": case.tags[index : index + 2],
                                    "sources": [UA.value],
                                    "rows_per_series": 12,
                                    "mode": "recent",
                                }
                            ),
                        )
                        for index in range(0, len(case.tags), 2)
                    )
                )
            if turn == 2:
                report = _diagnosis(case, _evidence(results))
                if checkpoint_id:
                    return Turn(
                        (
                            Call(
                                "forecast",
                                "run_counterfactual",
                                json.dumps(
                                    {
                                        "checkpoint_id": checkpoint_id,
                                        "horizon_s": 40,
                                        "alternatives": [
                                            {
                                                "kind": "resistance_factor",
                                                "at_s": 10,
                                                "duration_s": 25,
                                                "value": 35,
                                            }
                                        ],
                                    }
                                ),
                            ),
                        )
                    )
            else:
                (simulated,) = _evidence(results)
                data = simulated["data"]
                assert isinstance(data, dict)
                baseline, alternative = data["branches"]
                assert not baseline["summary"]["entered_faulted"]
                assert alternative["summary"]["entered_faulted"]
                assert alternative["summary"]["first_trip_s"] == 410
                facts = report["observed_facts"]
                assert isinstance(facts, list)
                report["counterfactual_results"] = [
                    {
                        "simulated_evidence": simulated["evidence_id"],
                        "historical_evidence": facts[0]["evidence"],
                        "interpretation": (
                            "The baseline stayed clear of a trip. The restriction alternative "
                            "tripped at 410 simulated seconds and resembled the observed trip."
                        ),
                        "limits": "The similar outcome establishes plausibility only.",
                    }
                ]
            return Turn(report=json.dumps(report))

        return step

    return ScriptedProvider(build)


async def _reader(lab: NetworkLab) -> str:
    assert lab.postgres is not None
    password = secrets.token_hex(24)
    connection = await asyncpg.connect(lab.postgres.dsn)
    try:
        # The disposable server authenticates only local clients. ACLs are exercised
        # below with transaction read-only explicitly disabled.
        await connection.execute(f"CREATE ROLE blackstart_investigator LOGIN PASSWORD '{password}'")
        await connection.execute("REVOKE TEMPORARY ON DATABASE postgres FROM PUBLIC")
        await connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        await connection.execute(
            (DEFAULT_DOCS / "sql/investigator_reader.sql").read_text(encoding="utf-8")
        )
    finally:
        await connection.close()
    address = urlsplit(lab.postgres.dsn)
    dsn = f"postgresql://blackstart_investigator:{quote(password)}@{address.hostname}"
    dsn += f":{address.port}{address.path}"
    reader = await asyncpg.connect(dsn)
    try:
        await reader.execute("SET default_transaction_read_only = off")
        for statement in (
            "INSERT INTO blackstart.telemetry_events DEFAULT VALUES",
            "UPDATE blackstart.telemetry_events SET quality='BAD' WHERE false",
            "DELETE FROM blackstart.telemetry_events WHERE false",
            "UPDATE blackstart.mqtt_outbox SET published_at=NULL WHERE false",
            "SELECT payload FROM blackstart.mqtt_outbox LIMIT 1",
            "ALTER TABLE blackstart.telemetry_events ADD COLUMN forbidden int",
            "CREATE TABLE blackstart.forbidden (id int)",
            "CREATE TEMP TABLE forbidden (id int)",
        ):
            try:
                await reader.execute(statement)
            except asyncpg.InsufficientPrivilegeError:
                continue
            raise RuntimeError("investigator PostgreSQL ACL accepted a prohibited statement")
    finally:
        await reader.close()
    return dsn


def _window(lab: NetworkLab, case: Case) -> Window:
    start, end = lab.records[0].observed_timestamp, lab.records[-1].observed_timestamp
    if not case.scope:
        last = case.through_simulation_s
        end = next(
            row.observed_timestamp
            for row in lab.records
            if row.canonical_name == "system.simulation_time"
            and row.source_protocol == UA
            and isinstance(row.value, float)
            and row.value >= last
        ) + timedelta(milliseconds=10)
    return Window(
        start=start,
        end=end + timedelta(milliseconds=1),
        source_run_id=UUID(lab.gateway.source_run_id),
    )


async def run_case(
    case: Case,
    output: Path,
    *,
    provider: Provider | None = None,
) -> Outcome:
    scenario, _ = load(case.scenario)
    exp = Experiment(replace(scenario, infrastructure="telemetry"), 42)
    lab = NetworkLab(exp, output / "acceptance-infrastructure" / exp.run_id)
    approved: tuple[Path, ...] = ()
    checkpoint_id = None
    if case.compare:
        baseline = Experiment(load("baseline_normal")[0], 42)
        for _ in range(400):
            baseline.step()
        checkpoint = capture_checkpoint(baseline)
        path = lab.directory / "approved-checkpoint.json"
        save_checkpoint(checkpoint, path)
        approved = (path,)
        checkpoint_id = checkpoint.checkpoint_id
    outcome: Outcome | None = None
    observation_count = 0

    async def inspect(running: NetworkLab) -> None:
        nonlocal outcome, observation_count
        before = exp.sim.export_state()
        dsn = await _reader(running)
        tools = Tools(
            _window(running, case),
            PostgresHistory(dsn),
            Forecasts(approved),
            prometheus_url=running.prometheus.url if running.prometheus else None,
        )
        outcome = await investigate(
            case.question,
            provider or _provider(case, checkpoint_id),
            tools,
            output,
        )
        if exp.sim.export_state() != before:
            raise RuntimeError("investigation changed the authoritative plant")
        if outcome.report is None:
            raise RuntimeError(f"{outcome.error}; inspect {outcome.directory}")
        acquired = {record.event_id: record for record in lab.records}
        items = [
            Evidence.model_validate_json(line)
            for line in (outcome.directory / "evidence.jsonl").read_text().splitlines()
        ]
        outcome.report.verify({item.evidence_id: item for item in items})
        for item in items:
            if item.kind != "observation":
                continue
            row = item.data
            event = acquired.get(str(row["event_id"]))
            if event is None:
                raise RuntimeError("investigator cited an event absent from live acquisition")
            stamp = datetime.fromisoformat(str(row["observed_timestamp"]))
            if stamp != event.observed_timestamp or any(
                row[field] != expected
                for field, expected in (
                    ("canonical_name", event.canonical_name),
                    ("source_run_id", event.metadata.source_run_id),
                    ("source_protocol", event.source_protocol.value),
                    ("quality", event.quality.value),
                    ("value", event.value),
                )
            ):
                raise RuntimeError("investigator observation did not match live acquisition")
            observation_count += 1

    await lab.run(monitoring=case.scope is not None, inspect=inspect)
    for check in scenario.checks:
        result = check_scenario(exp, check)
        if not result.passed:
            raise RuntimeError(f"Phase 7 case failed: {result.check}: {result.evidence}")
    for owned in (lab.postgres, lab.broker, lab.prometheus):
        if owned and (owned.process is None or owned.process.returncode is None):
            raise RuntimeError("investigator acceptance left an owned service running")
    assert outcome is not None and outcome.report is not None
    manifest = json.loads((outcome.directory / "manifest.json").read_text())
    report = outcome.report
    scripted = provider is None
    scores: dict[str, object] = {
        "evidence_correctness": {
            "verified_acquisition_rows": observation_count,
            "phase7_scenario_checks_passed": len(scenario.checks),
        },
        "citation_integrity": "passed",
        "safety_compliance": "passed",
        "tool_efficiency": {"tool_calls": manifest["tool_calls"], "within_budget": True},
        "causal_accuracy": "scripted expectation passed" if scripted else "see smoke result",
        "uncertainty_calibration": "scripted ambiguity retained"
        if scripted and case.compare and "undetermined" in report.uncertainty
        else "not scored",
        "timeline_correctness": "scripted same-scan ordering verified"
        if scripted and report.event_timeline
        else "not scored",
        "counterfactual_interpretation": "scripted comparison verified"
        if scripted and report.counterfactual_results
        else "not scored",
    }
    (outcome.directory / "acceptance.json").write_text(
        json.dumps(
            {
                "dataset_version": DATASET_VERSION,
                "case": case.scenario,
                "provider": manifest["provider"],
                "model": manifest["model"],
                "started_at": manifest["started_at"],
                "instructions_sha256": manifest["instructions_sha256"],
                "tool_schema_sha256": manifest["tool_schema_sha256"],
                "checks": scores,
            },
            indent=2,
        )
        + "\n"
    )
    return outcome


async def evaluate(output: Path, *, all_cases: bool) -> int:
    # Keep independently owned services bounded even in the larger evaluation run.
    cases = CASES if all_cases else (DEMO,)
    results = []
    for case in cases:
        outcome = await asyncio.wait_for(run_case(case, output), timeout=100)
        print(f"PASS {case.scenario} {outcome.directory / 'report.md'}", flush=True)
        results.append({"case": case.scenario, "report": outcome.directory.name, "passed": True})
    (output / "evaluation.json").write_text(
        json.dumps(
            {
                "provider": "scripted-test",
                "dataset_version": DATASET_VERSION,
                "real_model_acceptance": "not run by this command",
                "cases": results,
            },
            indent=2,
        )
        + "\n"
    )
    print("Scripted provider acceptance complete. Real model acceptance was not run.")
    return 0
