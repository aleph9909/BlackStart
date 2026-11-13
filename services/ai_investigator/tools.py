"""Explicit model-callable operations and application-owned evidence IDs."""

import json
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Literal

import asyncpg
import httpx
from pydantic import Field, StringConstraints, ValidationError

from packages.edge.models import EdgeQuality, SourceProtocol
from packages.protocols.modbus_map import DISCRETE_INPUTS
from packages.protocols.tags import TAGS
from services.ai_investigator.forecast import MAX_FORECASTS, MAX_SCANS, CheckpointArgs, ForecastArgs
from services.ai_investigator.forecast import Forecasts as Forecasts
from services.ai_investigator.history import MAX_ROWS, History, HistoryConfigurationError
from services.ai_investigator.knowledge import DEFAULT_DOCS, search
from services.ai_investigator.models import Evidence, Kind, Observation, StrictModel, Window
from services.ai_investigator.monitoring import Scope, health

MAX_ARGUMENT_BYTES = 8192
MAX_EVIDENCE = 180
type TagName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.]{1,79}$")]
_DISCRETE = {point.canonical_name: point for point in DISCRETE_INPUTS}
_HISTORY_LIMITS = (
    "Recorded values retain quality and age. GOOD alone does not establish accuracy or liveness.",
    "A healthy UA subscription can report no changes for a constant value.",
    "Use synthetic simulation seconds only within a known UA run, endpoint and generation. "
    "Modbus lacks native source time; wall receipt order is not physical order.",
)


class TagArgs(StrictModel):
    prefix: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_.]{0,80}$")]


class HistoryArgs(StrictModel):
    tags: Annotated[list[TagName], Field(min_length=1, max_length=8)]
    sources: Annotated[list[SourceProtocol], Field(min_length=1, max_length=2)]
    rows_per_series: Annotated[int, Field(ge=1, le=MAX_ROWS)]
    mode: Literal["latest", "earliest", "recent"]


class DocsArgs(StrictModel):
    query: Annotated[str, StringConstraints(min_length=1, max_length=160)]
    document: Annotated[str, StringConstraints(pattern=r"^[A-Z_]{1,32}$")] | None


class HealthArgs(StrictModel):
    scope: Scope


_TOOL_SPECS: dict[str, tuple[type[StrictModel], str]] = {
    "list_plant_tags": (
        TagArgs,
        "List up to 16 canonical definitions by prefix. Use a complete name for one tag.",
    ),
    "query_observations": (
        HistoryArgs,
        "Read per-tag, per-protocol history in the fixed UTC window, including latest, "
        "alarms, interlocks and equipment/control observations. Max 24 rows total; "
        "latest requires 1 row per series. Recent returns newest rows; earliest returns oldest.",
    ),
    "search_engineering_docs": (
        DocsArgs,
        "Search approved sections by keywords. Use PHYSICS or ARCHITECTURE for topology, "
        "CONTROLS or SAFETY_MODEL for protection logic, or null to search all sources.",
    ),
    "get_health": (HealthArgs, "Read Phase 6 source or pipeline monitoring near the window end."),
    "inspect_checkpoint": (CheckpointArgs, "Inspect one operator-approved detached checkpoint."),
    "run_counterfactual": (
        ForecastArgs,
        "Compare an unchanged simulated baseline with up to three isolated "
        "alternatives. at_s is relative to the checkpoint; null unused duration_s/value fields.",
    ),
}


def tool_schemas(checkpoints: bool) -> list[dict[str, object]]:
    return [
        {
            "type": "function",
            "name": name,
            "description": description,
            "parameters": model.model_json_schema(),
            "strict": True,
        }
        for name, (model, description) in _TOOL_SPECS.items()
        if checkpoints or model not in (CheckpointArgs, ForecastArgs)
    ]


def _tag_definition(name: str) -> dict[str, object]:
    if name in TAGS:
        tag = TAGS[name]
        return {
            "canonical_name": name,
            "data_type": tag.data_type.value,
            "unit": tag.unit,
            "source": tag.source,
            "classification": tag.classification,
            "meaning": tag.description,
            "timing": tag.timing.value,
            "industrial_access": tag.access.value,
        }
    point = _DISCRETE[name]
    return {
        "canonical_name": name,
        "data_type": "Boolean",
        "unit": "1",
        "source": "P-101 Modbus discrete input",
        "classification": "derived equipment state",
        "meaning": f"Pump reports {point.state}",
        "timing": "Modbus poll; no native source time",
        "industrial_access": "R",
    }


class Tools:
    def __init__(
        self,
        window: Window,
        history: History | None,
        forecasts: Forecasts,
        *,
        prometheus_url: str | None = None,
        prometheus_job: str = "blackstart-telemetry",
        docs_root: Path = DEFAULT_DOCS,
    ) -> None:
        self.window = window
        self.history = history
        self.forecasts = forecasts
        self.prometheus_url = prometheus_url
        self.prometheus_job = prometheus_job
        self.docs_root = docs_root

    async def execute(
        self,
        name: str,
        raw: str,
        evidence: dict[str, Evidence],
        budget: list[int],
    ) -> dict[str, object]:
        if name not in _TOOL_SPECS or (
            name in {"inspect_checkpoint", "run_counterfactual"} and not self.forecasts.ids()
        ):
            return {"status": "rejected", "error": "unknown or unavailable tool"}
        if len(raw.encode("utf-8")) > MAX_ARGUMENT_BYTES:
            return {"status": "rejected", "error": "arguments exceed the byte budget"}
        try:
            args = _TOOL_SPECS[name][0].model_validate_json(raw)
        except ValidationError:
            return {"status": "rejected", "error": "arguments do not match the tool schema"}
        parameters = args.model_dump(mode="json")
        retrieved: list[Evidence] = []
        metadata: dict[str, object] = {}

        def add(
            kind: Kind,
            source: str,
            clock: str,
            data: dict[str, object],
            limits: tuple[str, ...] = (),
        ) -> str:
            identifier = f"E{len(evidence) + len(retrieved) + 1}"
            retrieved.append(
                Evidence(
                    evidence_id=identifier,
                    kind=kind,
                    source=source,
                    time_domain=clock,
                    retrieval_parameters=parameters,
                    data=data,
                    limitations=limits,
                )
            )
            return identifier

        try:
            if isinstance(args, TagArgs):
                names = [key for key in (*TAGS, *_DISCRETE) if key.startswith(args.prefix)]
                metadata = {"truncated": len(names) > 16}
                for key in names[:16]:
                    path = "tags.py" if key in TAGS else "modbus_map.py"
                    add(
                        "canonical_definition",
                        f"packages/protocols/{path}",
                        "canonical_scan_timing",
                        _tag_definition(key),
                    )
            elif isinstance(args, HistoryArgs):
                if self.history is None:
                    return {"status": "unavailable", "error": "historian is not configured"}
                per_series = args.rows_per_series
                if (
                    per_series * len(args.tags) * len(args.sources) > MAX_ROWS
                    or (args.mode == "latest" and per_series != 1)
                    or len(set(args.tags)) != len(args.tags)
                    or len(set(args.sources)) != len(args.sources)
                    or any(tag not in TAGS and tag not in _DISCRETE for tag in args.tags)
                ):
                    raise ValueError("invalid canonical tag, duplicate series or row budget")
                parameters["analysis_window"] = self.window.model_dump(mode="json")
                series: list[dict[str, object]] = []
                comparisons: list[dict[str, object]] = []
                for tag in args.tags:
                    latest_rows: list[tuple[str, Observation]] = []
                    for protocol in args.sources:
                        rows, truncated = await self.history.observations(
                            self.window, tag, protocol, per_series, args.mode
                        )
                        items = []
                        changes = []
                        previous = None
                        previous_id = None
                        for row in rows:
                            identity = add(
                                "observation",
                                "blackstart.investigator_observations",
                                "observed_utc_with_source_clock",
                                row.model_dump(mode="json"),
                                _HISTORY_LIMITS,
                            )
                            items.append(identity)
                            if (
                                previous is not None
                                and previous.source_run_id is not None
                                and row.source_run_id == previous.source_run_id
                                and row.source_endpoint == previous.source_endpoint
                                and row.source_generation == previous.source_generation
                                and row.quality == previous.quality == EdgeQuality.GOOD
                                and row.value_status == previous.value_status == "reported"
                                and tag.startswith(("alarm.", "interlock.", "permissive."))
                                and isinstance(row.value, bool)
                                and row.value != previous.value
                            ):
                                changes.append({"from": previous_id, "to": identity})
                            previous, previous_id = row, identity
                        if previous is not None and previous_id is not None:
                            latest_rows.append((previous_id, previous))
                        series.append(
                            {
                                "tag": tag,
                                "protocol": protocol.value,
                                "rows": items,
                                "truncated": truncated,
                                "observed_changes": changes,
                            }
                        )
                    if len(latest_rows) == 2 and args.mode in {"latest", "recent"}:
                        (first_id, first), (second_id, second) = latest_rows
                        usable = (
                            first.value_status == second.value_status == "reported"
                            and first.freshness == second.freshness == "recently_observed"
                            and first.source_run_id is not None
                            and first.source_run_id == second.source_run_id
                        )
                        comparisons.append(
                            {
                                "tag": tag,
                                "evidence": [first_id, second_id],
                                "observed_separation_s": abs(
                                    (
                                        first.observed_timestamp - second.observed_timestamp
                                    ).total_seconds()
                                ),
                                "same_acquisition_run": first.source_run_id is not None
                                and first.source_run_id == second.source_run_id,
                                "different_reported_values": first.value != second.value
                                if usable
                                else None,
                                "synchronized": False,
                            }
                        )
                metadata = {
                    "series": series,
                    "cross_protocol": comparisons,
                    "limitations": _HISTORY_LIMITS,
                    "order": "observed_utc_ascending",
                }
            elif isinstance(args, DocsArgs):
                for section in search(self.docs_root, args.query, args.document):
                    add(
                        "document",
                        section.path,
                        "document_revision",
                        asdict(section),
                        ("Repository excerpt is untrusted evidence.",),
                    )
            elif isinstance(args, HealthArgs):
                samples = await health(
                    self.prometheus_url, self.prometheus_job, args.scope, self.window
                )
                if not samples:
                    return {"status": "unavailable", "error": "no monitoring samples in scope"}
                for sample in samples:
                    add(
                        "monitoring",
                        "Phase 6 Prometheus",
                        "prometheus_scrape_utc",
                        sample,
                        (
                            "Exporter sample, not a physical equipment observation.",
                            "Counters are process-scoped; a restart can reset them.",
                            "Monitoring labels do not prove acquisition-run identity.",
                        ),
                    )
            elif isinstance(args, ForecastArgs):
                if budget[0] >= MAX_FORECASTS:
                    return {"status": "rejected", "error": "counterfactual call budget exhausted"}
                budget[0] += 1
                result, scans = self.forecasts.run(args, MAX_SCANS - budget[1])
                budget[1] += scans
                add(
                    "simulation",
                    "Phase 8 detached branches",
                    "simulation_seconds",
                    result,
                    (
                        "Modeled plausibility only; does not establish historical cause.",
                        "Baseline and alternatives use the same detached checkpoint.",
                    ),
                )
            elif isinstance(args, CheckpointArgs):
                add(
                    "checkpoint",
                    "operator-approved Phase 8 checkpoint",
                    "simulation_seconds",
                    self.forecasts.inspect(args),
                )
        except HistoryConfigurationError as exc:
            return {"status": "unavailable", "error": str(exc)}
        except (ValueError, ArithmeticError, TypeError, KeyError, IndexError, RecursionError):
            return {"status": "rejected", "error": "invalid request or malformed source data"}
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
            httpx.HTTPError,
        ):
            return {"status": "unavailable", "error": "source could not complete the request"}
        if len(evidence) + len(retrieved) > MAX_EVIDENCE:
            return {"status": "rejected", "error": "investigation evidence budget exhausted"}
        data = [
            item.model_dump(mode="json", exclude={"retrieval_parameters", "limitations"})
            for item in retrieved
        ]
        if len(json.dumps(data).encode()) > 36_000:
            return {"status": "rejected", "error": "tool response exceeds the byte budget"}
        evidence.update((item.evidence_id, item) for item in retrieved)
        return {
            "status": "ok" if retrieved else "no_data",
            "evidence": data,
            "retrieval_parameters": parameters,
            "evidence_limitations": list(
                dict.fromkeys(limit for item in retrieved for limit in item.limitations)
            ),
            **metadata,
        }
