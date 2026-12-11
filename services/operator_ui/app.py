"""Same-origin workstation API and static frontend. No plant command endpoints."""

import asyncio
import json
import os
import shutil
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, StringConstraints
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.trustedhost import TrustedHostMiddleware

from packages.edge.models import SourceProtocol
from packages.protocols.tags import TAGS
from services.ai_investigator.agent import investigate
from services.ai_investigator.forecast import Forecasts
from services.ai_investigator.history import HistoryConfigurationError, PostgresHistory
from services.ai_investigator.knowledge import DEFAULT_DOCS
from services.ai_investigator.models import StrictModel, Window
from services.ai_investigator.monitoring import Scope, health
from services.ai_investigator.provider import OpenAIProvider, Provider
from services.ai_investigator.tools import Tools
from services.digital_twin.checkpoint import load_checkpoint
from services.fault_lab.scenario import load
from services.operator_ui import audit, experiments, observations

ALARMS = tuple(name for name in TAGS if name.startswith("alarm."))
SSE_LIMIT = 16
DOWNLOADS = frozenset(
    {
        "report.md",
        "manifest.json",
        "scenario.json",
        "physical_trace.jsonl",
        "reported_trace.jsonl",
        "observed_trace.jsonl",
        "fault_events.jsonl",
        "assertions.json",
        "comparison.csv",
        "comparison.json",
        "report.json",
        "evidence.jsonl",
        "counterfactuals.json",
        "tool_calls.jsonl",
    }
)


@dataclass(frozen=True)
class Settings:
    live: Path
    artifacts: Path
    checkpoints: Path
    starter: Path
    operations: Path
    frontend: Path
    reader_dsn: str | None = None
    prometheus: str | None = None
    grafana_port: int = 3000
    native_lab: bool = False
    hosts: tuple[str, ...] = ("localhost", "127.0.0.1", "[::1]")

    @classmethod
    def from_env(cls) -> "Settings":
        root = Path(os.environ.get("BLACKSTART_UI_DATA", "artifacts/operator"))
        return cls(
            live=Path(os.environ.get("BLACKSTART_LIVE_SNAPSHOT", str(root / "live.json"))),
            artifacts=root / "jobs",
            checkpoints=Path(
                os.environ.get("BLACKSTART_APPROVED_CHECKPOINTS", "local/checkpoints")
            ),
            starter=Path(
                os.environ.get("BLACKSTART_STARTER_CHECKPOINT", str(root / "starter.json"))
            ),
            operations=Path(
                os.environ.get("BLACKSTART_OPERATIONS_EXPORT", "local/audit/operations.sqlite3")
            ),
            frontend=Path(os.environ.get("BLACKSTART_UI_DIST", "web/dist")),
            reader_dsn=os.getenv("BLACKSTART_INVESTIGATOR_DSN"),
            prometheus=os.getenv("BLACKSTART_INVESTIGATOR_PROMETHEUS_URL"),
            grafana_port=int(os.environ.get("BLACKSTART_GRAFANA_PORT", "3000")),
            native_lab=os.environ.get("BLACKSTART_NATIVE_EXPERIMENTS") == "1",
        )


class Question(StrictModel):
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]
    minutes: Literal[5, 15, 60] = 15
    source_run_id: Annotated[UUID, Field(strict=False)] | None = None


def recent(minutes: int, source_run_id: UUID | None = None) -> Window:
    now = datetime.now(UTC)
    return Window(start=now - timedelta(minutes=minutes), end=now, source_run_id=source_run_id)


def create_app(settings: Settings, provider: Provider | None = None) -> FastAPI:
    jobs = experiments.Jobs(settings.artifacts)
    streams = 0
    closed = asyncio.Event()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        closed.clear()
        jobs.recover()
        try:
            yield
        finally:
            closed.set()
            await jobs.close()

    app = FastAPI(
        title="BlackStart operator interface",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.hosts))

    @app.middleware("http")
    async def boundary(request: Request, call_next: RequestResponseEndpoint) -> Response:
        # A foreign page cannot send the custom header without a successful CORS preflight.
        if request.method == "POST":
            try:
                size = int(request.headers.get("content-length", "-1"))
            except ValueError:
                size = -1
            if request.headers.get("x-blackstart-ui") != "1":
                return JSONResponse({"detail": "Workstation request header required."}, 403)
            if not 1 <= size <= 16384:
                return JSONResponse({"detail": "Request body size is outside the limit."}, 413)
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return JSONResponse({"detail": "Use an application/json body."}, 415)
        response: Response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'"
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        issues = [
            {"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in exc.errors()
        ]
        return JSONResponse({"detail": "Invalid input.", "issues": issues}, status_code=422)

    @app.get("/api/ready")
    async def ready() -> dict[str, object]:
        live = observations.live_snapshot(settings.live)
        if live["connection"] != "live":
            raise HTTPException(503, "Waiting for the simulation owner.")
        return {"ready": True}

    @app.get("/api/config")
    async def config() -> dict[str, object]:
        return {
            "ai_available": provider is not None or bool(os.getenv("OPENAI_API_KEY")),
            "grafana_port": settings.grafana_port,
            "history_available": settings.reader_dsn is not None,
        }

    @app.get("/api/live")
    async def live() -> dict[str, object]:
        return observations.live_snapshot(settings.live)

    @app.get("/api/live/stream")
    async def stream(request: Request) -> StreamingResponse:
        nonlocal streams

        async def events() -> AsyncIterator[str]:
            nonlocal streams
            if streams >= SSE_LIMIT:
                yield "retry: 5000\n\n"
                return
            streams += 1
            try:
                yield "retry: 1500\n\n"
                # Reconnect periodically so a shutdown can drain without indefinite SSE.
                for _ in range(120):
                    if closed.is_set() or await request.is_disconnected():
                        break
                    data = observations.live_snapshot(settings.live)
                    yield f"data: {json.dumps(data, allow_nan=False)}\n\n"
                    await asyncio.sleep(0.75)
            finally:
                streams -= 1

        return StreamingResponse(
            events(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @app.get("/api/history")
    async def history(
        tag: Annotated[str, Query(max_length=80)],
        minutes: Annotated[int, Query(ge=1, le=60)] = 15,
        protocol: SourceProtocol = SourceProtocol.OPC_UA,
        source_run_id: UUID | None = None,
    ) -> dict[str, object]:
        if tag not in TAGS:
            raise HTTPException(404, "Unknown canonical tag.")
        if not settings.reader_dsn:
            raise HTTPException(503, "Historian reader is unavailable.")
        try:
            return await observations.history(
                settings.reader_dsn, recent(minutes, source_run_id), tag, protocol
            )
        except (asyncpg.PostgresError, OSError, TimeoutError, HistoryConfigurationError) as exc:
            raise HTTPException(503, "Historian query unavailable.") from exc

    @app.get("/api/health")
    async def system_health() -> dict[str, object]:
        async def read(scope: Scope) -> list[dict[str, object]] | None:
            try:
                return await health(settings.prometheus, "blackstart-telemetry", scope, recent(1))
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                return None

        sources, pipeline = await asyncio.gather(read("sources"), read("pipeline"))
        return {"sources": sources, "pipeline": pipeline, "alarm_tags": ALARMS}

    @app.get("/api/scenarios")
    async def scenarios() -> list[dict[str, object]]:
        return experiments.scenario_catalog(settings.native_lab)

    @app.get("/api/checkpoints")
    async def checkpoints() -> list[dict[str, object]]:
        paths = experiments.approved_paths(settings.checkpoints, settings.starter)
        try:
            return [
                experiments.checkpoint_info(load_checkpoint(path), path == settings.starter)
                for path in paths
            ]
        except (ValueError, OSError) as exc:
            raise HTTPException(503, "Checkpoint registry contains an invalid record.") from exc

    @app.get("/api/operations")
    async def operations(
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        before: Annotated[int | None, Query(ge=1)] = None,
    ) -> dict[str, object]:
        try:
            return await asyncio.to_thread(
                audit.snapshot, settings.operations.resolve(), limit, before
            )
        except (ValueError, sqlite3.Error, OSError) as exc:
            raise HTTPException(503, "Operations snapshot could not be read.") from exc

    def submit(kind: experiments.Kind, work: experiments.Work) -> dict[str, str]:
        try:
            job = jobs.submit(kind, work)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"id": str(job.identity), "status": "running"}

    @app.post("/api/faults", status_code=202)
    async def run_fault(body: experiments.FaultInput) -> dict[str, str]:
        try:
            scenario, definition = load(body.scenario)
        except (OSError, ValueError) as exc:
            raise HTTPException(404, "Unknown built-in scenario.") from exc
        if scenario.infrastructure not in {"none", "protocols"} and not settings.native_lab:
            raise HTTPException(409, "This scenario requires disposable native lab services.")

        async def run(job: experiments.Job) -> dict[str, object]:
            return await experiments.fault(job, scenario, definition, body.seed)

        return submit("fault", run)

    @app.post("/api/twins", status_code=202)
    async def run_twin(body: experiments.TwinInput) -> dict[str, str]:
        try:
            checkpoint, branches = experiments.prepare_twin(
                body, experiments.approved_paths(settings.checkpoints, settings.starter)
            )
        except (ValueError, OSError) as exc:
            raise HTTPException(
                422, "Check the approved checkpoint, horizon and intervention range."
            ) from exc

        async def run(job: experiments.Job) -> dict[str, object]:
            return await experiments.twin(job, checkpoint, branches, body.horizon_s)

        return submit("twin", run)

    @app.post("/api/investigations", status_code=202)
    async def run_investigation(body: Question) -> dict[str, str]:
        if provider is None and not os.getenv("OPENAI_API_KEY"):
            raise HTTPException(
                503, "Configure a server-side OpenAI key to enable the investigator."
            )

        async def run(job: experiments.Job) -> dict[str, object]:
            forecasts = Forecasts(
                experiments.approved_paths(settings.checkpoints, settings.starter)
            )
            tools = Tools(
                recent(body.minutes, body.source_run_id),
                PostgresHistory(settings.reader_dsn) if settings.reader_dsn else None,
                forecasts,
                prometheus_url=settings.prometheus,
                docs_root=DEFAULT_DOCS,
            )
            job.update("running", "Retrieving evidence and validating conclusions")
            owned = (
                OpenAIProvider(model=os.getenv("BLACKSTART_INVESTIGATOR_MODEL"))
                if provider is None
                else None
            )
            try:
                model = provider if provider is not None else owned
                assert model is not None
                outcome = await investigate(
                    body.question, model, tools, job.directory, timeout_s=90
                )
            finally:
                if owned is not None:
                    await owned.close()
            files = [p.name for p in outcome.directory.iterdir() if p.name in DOWNLOADS]
            for name in files:
                shutil.copyfile(outcome.directory / name, job.directory / name)
            return {
                "investigation_id": outcome.directory.name,
                "outcome": "validated" if outcome.report else "incomplete",
                "error": "No validated report was produced." if outcome.report is None else None,
                "report": outcome.report.model_dump(mode="json") if outcome.report else None,
                "evidence": [
                    json.loads(line)
                    for line in (job.directory / "evidence.jsonl").read_text().splitlines()
                ],
                "files": sorted(files),
            }

        return submit("investigation", run)

    @app.get("/api/jobs")
    async def list_jobs(kind: experiments.Kind) -> list[dict[str, object]]:
        records = []
        for path in settings.artifacts.glob("*/job.json"):
            data = json.loads(path.read_text())
            if data["kind"] == kind:
                records.append({key: data[key] for key in ("id", "kind", "status", "created_at")})
        return sorted(records, key=lambda item: str(item["created_at"]), reverse=True)[:15]

    @app.get("/api/jobs/{identity}")
    async def job_status(identity: UUID) -> JSONResponse:
        path = settings.artifacts / str(identity) / "job.json"
        if not path.is_file():
            raise HTTPException(404, "Run not found.")
        return JSONResponse(json.loads(path.read_text()))

    @app.get("/api/jobs/{identity}/files/{name}")
    async def download(identity: UUID, name: str) -> FileResponse:
        path = settings.artifacts / str(identity) / name
        if name not in DOWNLOADS or not path.is_file():
            raise HTTPException(404, "Artifact not found.")
        return FileResponse(path, media_type="application/octet-stream", filename=name)

    if (settings.frontend / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=settings.frontend / "assets"), name="assets")

    @app.get("/")
    async def workstation() -> FileResponse:
        entry = settings.frontend / "index.html"
        if not entry.is_file():
            raise HTTPException(503, "Build the workstation frontend first.")
        return FileResponse(entry)

    return app


def app_from_env() -> FastAPI:
    return create_app(Settings.from_env())
