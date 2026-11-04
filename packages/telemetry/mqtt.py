"""MQTT 5 QoS 1 publisher of committed PostgreSQL outbox entries only."""

import asyncio

import aiomqtt

from packages.edge.models import utc_now
from packages.telemetry.config import MqttConfig, PipelineConfig
from packages.telemetry.health import HealthTracker
from packages.telemetry.observation import LatencyObserver, notify
from packages.telemetry.repository import DB_ERRORS, TelemetryRepository


class MqttPublisher:
    def __init__(
        self,
        repository: TelemetryRepository,
        config: MqttConfig,
        pipeline: PipelineConfig,
        database_health: HealthTracker,
    ) -> None:
        self.repository, self.config, self.pipeline = repository, config, pipeline
        self.database_health = database_health
        self.health = HealthTracker()
        self.pending_outbox: int | None = None
        self.published_records = 0
        self.on_published: LatencyObserver | None = None
        self.observer_errors = 0

    async def _publish(self, client: aiomqtt.Client) -> None:
        failures = 0
        while True:
            try:
                await self.repository.initialize()
                entries = await self.repository.pending(self.pipeline.outbox_batch_size)
                self.database_health.connected()
                for entry in entries:
                    await self.repository.begin_attempt(entry)
                    try:
                        # aiomqtt awaits PUBACK for QoS 1. No mark occurs before acknowledgement.
                        await client.publish(entry.topic, entry.payload, qos=1, retain=False)
                    except aiomqtt.MqttError as error:
                        try:
                            await self.repository.failed_attempt(entry, error)
                        except DB_ERRORS as database_error:
                            self.database_health.failed(database_error)
                        raise
                    acknowledged_at = utc_now()
                    if entry.created_at is not None:
                        self.observer_errors += int(
                            not notify(self.on_published, entry.created_at, acknowledged_at)
                        )
                    self.health.succeeded()
                    # A crash/DB loss between PUBACK and this update permits a replay.
                    await self.repository.published(entry)
                    self.published_records += 1
                self.pending_outbox = await self.repository.pending_count()
                failures = 0
                await asyncio.sleep(
                    0
                    if len(entries) == self.pipeline.outbox_batch_size
                    else self.pipeline.publish_interval_s
                )
            except DB_ERRORS as error:
                self.database_health.failed(error)
                self.pending_outbox = None
                failures += 1
                await asyncio.sleep(self.repository.config.backoff.delay(failures))

    @staticmethod
    async def _watch(client: aiomqtt.Client) -> None:
        # No subscriptions are created. The iterator also wakes on transport failure,
        # which detects idle broker loss without subscribing to any command namespace.
        async for _message in client.messages:
            pass
        raise aiomqtt.MqttError("MQTT connection closed")

    async def _session(self, client: aiomqtt.Client) -> None:
        tasks = [
            asyncio.create_task(self._publish(client)),
            asyncio.create_task(self._watch(client)),
        ]
        try:
            finished, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in finished:
                await task
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def run(self) -> None:
        failures = 0
        try:
            while True:
                self.health.attempting()
                try:
                    async with aiomqtt.Client(
                        self.config.host,
                        self.config.port,
                        identifier=self.config.client_id,
                        protocol=aiomqtt.ProtocolVersion.V5,
                        username=self.config.username,
                        password=self.config.password,
                        timeout=self.config.timeout_s,
                        keepalive=10,
                        max_queued_incoming_messages=1,
                        max_queued_outgoing_messages=1,
                        max_inflight_messages=1,
                    ) as client:
                        self.health.connected()
                        failures = 0
                        await self._session(client)
                except (aiomqtt.MqttError, OSError, TimeoutError) as error:
                    self.health.failed(error)
                    failures += 1
                    await asyncio.sleep(self.config.backoff.delay(failures))
        finally:
            self.health.stopped()
