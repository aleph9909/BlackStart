"""Bounded record ingress -> atomic database ingest -> independent durable publisher."""

import asyncio
from collections.abc import AsyncIterable
from contextlib import suppress
from dataclasses import dataclass

from packages.edge.buffer import BufferClosed, EdgeBuffer
from packages.edge.models import TelemetryRecord, utc_now
from packages.telemetry.config import DatabaseConfig, MqttConfig, PipelineConfig
from packages.telemetry.health import HealthTracker, SinkHealth, SinkState
from packages.telemetry.mqtt import MqttPublisher
from packages.telemetry.observation import LatencyObserver, notify
from packages.telemetry.repository import DB_ERRORS, TelemetryRepository
from packages.telemetry.serialization import serialize
from packages.telemetry.topics import topic


@dataclass(frozen=True)
class PipelineHealth:
    database: SinkHealth
    mqtt: SinkHealth
    pending_outbox: int | None
    ingress_dropped: int
    shutdown_unconfirmed: int
    stored_events: int
    duplicate_events: int
    published_records: int


class TelemetryPipeline:
    def __init__(
        self,
        database: DatabaseConfig,
        mqtt: MqttConfig | None = None,
        config: PipelineConfig | None = None,
    ) -> None:
        self.config = config or PipelineConfig()
        self.repository = TelemetryRepository(database)
        self.ingress = EdgeBuffer(self.config.ingress_capacity)
        self.database_health = HealthTracker()
        self.publisher = MqttPublisher(
            self.repository, mqtt or MqttConfig(), self.config, self.database_health
        )
        self.stored_events = 0
        self.duplicate_events = 0
        self.shutdown_unconfirmed = 0
        self.on_ingested: LatencyObserver | None = None
        self.observer_errors = 0
        self._current: TelemetryRecord | None = None
        self._runner: asyncio.Task[None] | None = None
        self._writer_task: asyncio.Task[None] | None = None
        self._accepting = False
        self._stopped = False

    @property
    def health(self) -> PipelineHealth:
        return PipelineHealth(
            self.database_health.current,
            self.publisher.health.current,
            self.publisher.pending_outbox,
            self.ingress.dropped_records,
            self.shutdown_unconfirmed,
            self.stored_events,
            self.duplicate_events,
            self.publisher.published_records,
        )

    def accept(self, record: TelemetryRecord) -> None:
        if not self._accepting:
            raise RuntimeError("pipeline is not accepting records")
        if self._runner is not None and self._runner.done():
            self._runner.result()  # Surface programming/schema/auth errors; never retry blindly.
        serialize(record)
        topic(record.canonical_name, record.source_protocol)
        self.ingress.put(record)

    async def consume(self, records: AsyncIterable[TelemetryRecord]) -> None:
        async for record in records:
            self.accept(record)

    async def _write(self) -> None:
        failures = 0
        # Observe the durable backlog even in outbox-only mode with MQTT unavailable.
        # This database lifecycle is independent of whether an MQTT session can open.
        while True:
            try:
                self.database_health.attempting()
                await self.repository.initialize()
                self.publisher.pending_outbox = await self.repository.pending_count()
                self.database_health.connected()
                failures = 0
                break
            except DB_ERRORS as error:
                self.database_health.failed(error)
                failures += 1
                await asyncio.sleep(self.repository.config.backoff.delay(failures))
        while True:
            if self._current is None:
                try:
                    self._current = await self.ingress.get()
                except BufferClosed:
                    return
            try:
                if self.database_health.current.state != SinkState.CONNECTED:
                    self.database_health.attempting()
                await self.repository.initialize()
                inserted = await self.repository.store(self._current)
                committed_at = utc_now()
                if inserted:
                    self.observer_errors += int(
                        not notify(self.on_ingested, self._current.observed_timestamp, committed_at)
                    )
                self.database_health.succeeded()
                self.stored_events += int(inserted)
                self.duplicate_events += int(not inserted)
                self._current = None
                self.publisher.pending_outbox = await self.repository.pending_count()
                failures = 0
            except DB_ERRORS as error:
                self.database_health.failed(error)
                failures += 1
                await asyncio.sleep(self.repository.config.backoff.delay(failures))

    async def _run(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            self._writer_task = tasks.create_task(self._write())
            tasks.create_task(self.publisher.run())

    async def start(self) -> None:
        if self._runner is not None or self._stopped:
            raise RuntimeError("pipeline instance has already been used")
        self._accepting = True
        self._runner = asyncio.create_task(self._run())
        await asyncio.sleep(0)

    async def wait(self) -> None:
        if self._runner is None:
            raise RuntimeError("pipeline has not started")
        await asyncio.shield(self._runner)

    async def stop(self) -> None:
        if self._stopped:
            return
        self._accepting = False
        self.ingress.close()
        try:
            if self._runner is not None:
                try:
                    if self._writer_task is not None:
                        async with asyncio.timeout(self.config.drain_timeout_s):
                            await asyncio.shield(self._writer_task)
                except TimeoutError:
                    pass
                finally:
                    self._runner.cancel()
                    with suppress(asyncio.CancelledError):
                        await self._runner
        finally:
            self.shutdown_unconfirmed = len(self.ingress) + int(self._current is not None)
            self._stopped = True
            self.database_health.stopped()
            await self.repository.close()

    async def __aenter__(self) -> "TelemetryPipeline":
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.stop()
