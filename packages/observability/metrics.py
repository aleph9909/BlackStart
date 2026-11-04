"""Prometheus service snapshots and asynchronous cached PostgreSQL backlog sampling."""

import asyncio
import math
import time
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from threading import Thread
from wsgiref.simple_server import WSGIServer

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Histogram,
    ProcessCollector,
    start_http_server,
)
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric

from packages.edge.gateway import EdgeGateway
from packages.edge.models import SourceProtocol, utc_now
from packages.telemetry.health import SinkState
from packages.telemetry.pipeline import TelemetryPipeline
from packages.telemetry.repository import DB_ERRORS, OutboxStats

LATENCY_BUCKETS = (
    0.001,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
    300.0,
)
_PROTOCOLS = {SourceProtocol.OPC_UA: "opcua", SourceProtocol.MODBUS_TCP: "modbus"}


@dataclass(frozen=True)
class _OutboxSample:
    stats: OutboxStats | None = None
    last_success: datetime | None = None
    failures: int = 0


def _timestamp(value: datetime | None) -> float:
    return math.nan if value is None else value.timestamp()


def _gauge(name: str, description: str, value: float) -> GaugeMetricFamily:
    return GaugeMetricFamily(name, description, value=value)


def _counter(name: str, description: str, value: int) -> CounterMetricFamily:
    return CounterMetricFamily(name, description, value=value)


class ServiceMetrics:
    """One exporter for the existing same-process pipeline and optional gateway.

    Scrapes read memory only. A separate asyncio task samples count/min(created_at)
    over pending outbox rows, with repository connection/query timeouts. Work scales
    with pending backlog, never retained process history or HTTP scrape frequency.
    Future outbox creation UTC makes age unknown (NaN) while preserving the known
    pending count; clock skew must not appear as a fresh or empty backlog.
    Instances have one start/stop lifecycle and their own isolated registry.
    """

    def __init__(
        self,
        pipeline: TelemetryPipeline,
        gateway: EdgeGateway | None = None,
        *,
        host: str = "127.0.0.1",
        port: int = 9108,
        sample_interval_s: float = 1.0,
    ) -> None:
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("metrics port must be an integer from 0 to 65535")
        if not math.isfinite(sample_interval_s) or sample_interval_s < 1.0:
            raise ValueError("metrics sample interval must be finite and at least one second")
        self.pipeline, self.gateway = pipeline, gateway
        self.host, self.port = host, port
        self.sample_interval_s = sample_interval_s
        self.registry = CollectorRegistry()
        # Official process metrics include true process_start_time_seconds on Linux.
        ProcessCollector(registry=self.registry)
        self._started_at = time.time()
        self._started_monotonic = time.monotonic()
        self._outbox = _OutboxSample()
        self._server: WSGIServer | None = None
        self._thread: Thread | None = None
        self._sampler: asyncio.Task[None] | None = None
        self._used = False
        self._ingest = Histogram(
            "blackstart_telemetry_ingest_latency_seconds",
            "Application UTC after PostgreSQL commit acknowledgement minus edge-observed UTC; "
            "newly inserted events only.",
            buckets=LATENCY_BUCKETS,
            registry=self.registry,
        )
        self._publish = Histogram(
            "blackstart_telemetry_publish_latency_seconds",
            "Application UTC after MQTT QoS1 PUBACK minus durable outbox creation UTC; "
            "every acknowledged send, including possible replay before database marking.",
            buckets=LATENCY_BUCKETS,
            registry=self.registry,
        )
        self._invalid_latency = Counter(
            "blackstart_telemetry_latency_invalid_total",
            "Negative or non-finite real UTC latency samples excluded from histograms.",
            ["stage"],
            registry=self.registry,
        )
        for stage in ("ingest", "publish"):
            self._invalid_latency.labels(stage)
        self.registry.register(self)

    def _observe(self, origin: datetime, completed: datetime, *, publish: bool) -> None:
        seconds = (completed - origin).total_seconds()
        if seconds < 0 or not math.isfinite(seconds):
            self._invalid_latency.labels("publish" if publish else "ingest").inc()
            return
        (self._publish if publish else self._ingest).observe(seconds)

    def observe_ingest(self, observed_at: datetime, committed_at: datetime) -> None:
        self._observe(observed_at, committed_at, publish=False)

    def observe_publish(self, created_at: datetime, acknowledged_at: datetime) -> None:
        self._observe(created_at, acknowledged_at, publish=True)

    def collect(self) -> Iterator[Metric]:
        """Read existing immutable health snapshots; never increment progress on scrape."""
        pipeline = self.pipeline.health
        sample = self._outbox
        sampler_failed = self._sampler is not None and self._sampler.done()
        observer_failed = (
            self.pipeline.observer_errors + self.pipeline.publisher.observer_errors > 0
        )
        yield _gauge(
            "blackstart_postgres_up",
            "Existing database sink connected state.",
            float(pipeline.database.state == SinkState.CONNECTED),
        )
        yield _gauge(
            "blackstart_mqtt_up",
            "Existing MQTT sink connected state.",
            float(pipeline.mqtt.state == SinkState.CONNECTED),
        )
        counters = (
            (
                "blackstart_telemetry_ingested",
                "New events committed in this process.",
                pipeline.stored_events,
            ),
            (
                "blackstart_telemetry_duplicates",
                "Idempotent database replays in this process.",
                pipeline.duplicate_events,
            ),
            (
                "blackstart_telemetry_published",
                "PUBACKs subsequently marked in PostgreSQL.",
                pipeline.published_records,
            ),
            (
                "blackstart_telemetry_ingress_dropped",
                "Ingress overflow drops.",
                pipeline.ingress_dropped,
            ),
            (
                "blackstart_telemetry_shutdown_unconfirmed",
                "Unconfirmed records at shutdown.",
                pipeline.shutdown_unconfirmed,
            ),
            (
                "blackstart_mqtt_publish_failures",
                "MQTT connection/session/publication failures.",
                pipeline.mqtt.failures,
            ),
            (
                "blackstart_postgres_failures",
                "Pipeline database operation failures.",
                pipeline.database.failures,
            ),
        )
        for name, description, value in counters:
            yield _counter(name, description, value)
        for sink, health in (("postgres", pipeline.database), ("mqtt", pipeline.mqtt)):
            yield _gauge(
                f"blackstart_{sink}_last_success_timestamp_seconds",
                "Application UTC of last successful commit or acknowledged publish.",
                _timestamp(health.last_success),
            )
        known = (
            sample.stats is not None
            and not sampler_failed
            and pipeline.database.state == SinkState.CONNECTED
        )
        pending = float(sample.stats.pending) if known and sample.stats is not None else math.nan
        age = math.nan
        if known and sample.stats is not None:
            if sample.stats.oldest_created_at is None:
                age = 0.0
            else:
                elapsed = (utc_now() - sample.stats.oldest_created_at).total_seconds()
                age = elapsed if elapsed >= 0.0 else math.nan
        yield _gauge(
            "blackstart_mqtt_outbox_pending", "Sampled pending rows; NaN when unknown.", pending
        )
        yield _gauge(
            "blackstart_telemetry_outbox_oldest_age_seconds",
            "Real UTC age of oldest pending creation; NaN for unknown/future creation, "
            "zero for known empty backlog.",
            age,
        )
        yield _gauge(
            "blackstart_telemetry_ingress_records",
            "Current bounded ingress occupancy.",
            float(len(self.pipeline.ingress)),
        )
        yield _gauge(
            "blackstart_metrics_collection_up",
            "Asynchronous outbox sampler and timing observations are healthy.",
            float(sample.stats is not None and not sampler_failed and not observer_failed),
        )
        yield _gauge(
            "blackstart_metrics_last_collection_timestamp_seconds",
            "UTC of last successful asynchronous outbox sample; NaN before success.",
            _timestamp(sample.last_success),
        )
        yield _counter(
            "blackstart_metrics_collection_errors",
            "Failed asynchronous outbox samples.",
            sample.failures,
        )
        yield _gauge(
            "blackstart_service_start_timestamp_seconds",
            "Process exporter start UTC.",
            self._started_at,
        )
        observer_errors = CounterMetricFamily(
            "blackstart_metrics_observer_errors",
            "Timing observer failures isolated from delivery.",
            labels=["stage"],
        )
        observer_errors.add_metric(["ingest"], self.pipeline.observer_errors)
        observer_errors.add_metric(["publish"], self.pipeline.publisher.observer_errors)
        yield observer_errors
        yield _gauge(
            "blackstart_service_uptime_seconds",
            "Monotonic seconds since exporter creation.",
            time.monotonic() - self._started_monotonic,
        )
        if self.gateway is not None:
            yield from self._edge_metrics(self.gateway)

    @staticmethod
    def _edge_metrics(gateway: EdgeGateway) -> Iterator[Metric]:
        up = GaugeMetricFamily(
            "blackstart_edge_source_up",
            "Connected and acquisition error-free.",
            labels=["protocol"],
        )
        received = GaugeMetricFamily(
            "blackstart_edge_source_last_receive_timestamp_seconds",
            "Real UTC of last received observation; NaN before receive.",
            labels=["protocol"],
        )
        reconnects = CounterMetricFamily(
            "blackstart_edge_source_reconnects",
            "Successful reconnects after first connection.",
            labels=["protocol"],
        )
        failures = CounterMetricFamily(
            "blackstart_edge_source_failures",
            "Acquisition failures since source creation.",
            labels=["protocol"],
        )
        for protocol, health in gateway.health.items():
            labels = [_PROTOCOLS[protocol]]
            up.add_metric(labels, float(health.healthy))
            received.add_metric(labels, _timestamp(health.last_receive))
            reconnects.add_metric(labels, health.reconnect_count)
            failures.add_metric(labels, health.failures)
        yield from (up, received, reconnects, failures)
        yield _gauge(
            "blackstart_edge_buffer_records",
            "Current bounded edge FIFO occupancy.",
            float(len(gateway.buffer)),
        )
        yield _counter(
            "blackstart_edge_buffer_dropped", "Edge overflow drops.", gateway.buffer.dropped_records
        )
        yield _counter(
            "blackstart_edge_duplicate_records",
            "Exact replay observations suppressed.",
            gateway.dedupe.duplicate_records,
        )
        yield _counter(
            "blackstart_edge_dedupe_evictions",
            "Keys evicted from bounded replay memory.",
            gateway.dedupe.evicted_keys,
        )

    async def _sample_once(self) -> None:
        try:
            await self.pipeline.repository.initialize()
            stats = await self.pipeline.repository.outbox_stats()
        except DB_ERRORS:
            self._outbox = _OutboxSample(None, self._outbox.last_success, self._outbox.failures + 1)
        except Exception:
            # Mark unknown before surfacing a schema/programming failure; do not retry it.
            self._outbox = _OutboxSample(None, self._outbox.last_success, self._outbox.failures + 1)
            raise
        else:
            self._outbox = _OutboxSample(stats, utc_now(), self._outbox.failures)

    async def _sample(self) -> None:
        while True:
            await self._sample_once()
            await asyncio.sleep(self.sample_interval_s)

    async def start(self) -> None:
        if self._used:
            raise RuntimeError("metrics exporter instance has already been used")
        if (
            self.pipeline.on_ingested is not None
            or self.pipeline.publisher.on_published is not None
        ):
            raise RuntimeError("pipeline already has timing observers")
        self._server, self._thread = start_http_server(
            self.port, addr=self.host, registry=self.registry
        )
        self.port = self._server.server_port
        self._used = True
        self.pipeline.on_ingested = self.observe_ingest
        self.pipeline.publisher.on_published = self.observe_publish
        self._sampler = asyncio.create_task(self._sample())
        await asyncio.sleep(0)

    async def stop(self) -> None:
        if not self._used:
            return
        self.pipeline.on_ingested = None
        self.pipeline.publisher.on_published = None
        try:
            if self._sampler is not None:
                sampler, self._sampler = self._sampler, None
                sampler.cancel()
                with suppress(asyncio.CancelledError):
                    await sampler
        finally:
            if self._server is not None:
                await asyncio.to_thread(self._server.shutdown)
                self._server.server_close()
                self._server = None
            if self._thread is not None:
                await asyncio.to_thread(self._thread.join)
                self._thread = None

    async def __aenter__(self) -> "ServiceMetrics":
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.stop()
