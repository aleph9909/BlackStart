"""Exercise real Prometheus exposition, endpoint lifecycle and acknowledgement timing."""

import asyncio
import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from urllib.request import urlopen

import pytest
from aiomqtt import MqttError
from prometheus_client import generate_latest
from prometheus_client.parser import text_string_to_metric_families

from packages.edge.catalog import READ_ONLY_POINTS
from packages.edge.gateway import EdgeGateway
from packages.edge.models import EdgeQuality, SourceClock, SourceMetadata, SourceProtocol
from packages.edge.normalize import record
from packages.observability import ServiceMetrics
from packages.observability.metrics import LATENCY_BUCKETS
from packages.telemetry.config import DatabaseConfig
from packages.telemetry.pipeline import TelemetryPipeline
from packages.telemetry.repository import OutboxEntry, OutboxStats

NOW = datetime(2026, 11, 3, tzinfo=UTC)


def sample():
    return record(
        READ_ONLY_POINTS["pump.p101.flow"],
        16.0,
        EdgeQuality.GOOD,
        SourceProtocol.OPC_UA,
        "opc.tcp://credential-bearing-unbounded-endpoint/",
        NOW,
        SourceMetadata("pump.p101.flow", 1, SourceClock.SIMULATION_EPOCH),
        datetime(2000, 1, 1, tzinfo=UTC),
    )


def exposition(metrics):
    return generate_latest(metrics.registry).decode()


def samples(metrics):
    return [
        item
        for family in text_string_to_metric_families(exposition(metrics))
        for item in family.samples
    ]


def value(metrics, name, **labels):
    return next(
        item.value for item in samples(metrics) if item.name == name and item.labels == labels
    )


def test_snapshot_counters_do_not_increment_on_repeated_scrapes_and_labels_are_bounded():
    pipeline = TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/blackstart"))
    gateway = EdgeGateway(buffer_capacity=1, dedupe_capacity=1)
    metrics = ServiceMetrics(pipeline, gateway)
    gateway.opcua.health.connected()
    gateway.opcua.health.received(NOW)
    gateway.opcua.health.failed("private error", disconnected=True)
    gateway.opcua.health.connected()
    gateway.opcua.health.received(NOW)
    gateway._emit(sample())
    gateway._emit(sample())
    gateway._emit(
        replace(sample(), observed_timestamp=NOW + timedelta(seconds=1), source_timestamp=NOW)
    )
    pipeline.stored_events = 7
    pipeline.duplicate_events = 2
    pipeline.publisher.published_records = 5
    pipeline.database_health.failed(ConnectionError())
    pipeline.publisher.health.failed(ConnectionError())
    for _ in range(3):
        assert value(metrics, "blackstart_telemetry_ingested_total") == 7
        assert value(metrics, "blackstart_telemetry_duplicates_total") == 2
        assert value(metrics, "blackstart_telemetry_published_total") == 5
        assert value(metrics, "blackstart_edge_duplicate_records_total") == 1
        assert value(metrics, "blackstart_edge_dedupe_evictions_total") == 1
        assert value(metrics, "blackstart_edge_buffer_dropped_total") == 1
        assert value(metrics, "blackstart_edge_source_reconnects_total", protocol="opcua") == 1
        assert value(metrics, "blackstart_edge_source_failures_total", protocol="opcua") == 1
        assert value(metrics, "blackstart_edge_source_up", protocol="opcua") == 1
        assert math.isnan(value(metrics, "blackstart_mqtt_outbox_pending"))
    for item in samples(metrics):
        assert set(item.labels) <= {"protocol", "stage", "le"}
        if "protocol" in item.labels:
            assert item.labels["protocol"] in {"opcua", "modbus"}
    assert "credential-bearing" not in exposition(metrics)
    assert "private error" not in exposition(metrics)
    pipeline.stored_events += 1
    assert value(metrics, "blackstart_telemetry_ingested_total") == 8


def test_outbox_sample_unknown_failure_recovery_and_empty_are_distinct():
    async def exercise():
        pipeline = TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/blackstart"))
        pipeline.database_health.connected()
        metrics = ServiceMetrics(pipeline)
        assert math.isnan(value(metrics, "blackstart_mqtt_outbox_pending"))
        assert math.isnan(value(metrics, "blackstart_telemetry_outbox_oldest_age_seconds"))
        with (
            patch.object(pipeline.repository, "initialize", new=AsyncMock()),
            patch.object(
                pipeline.repository,
                "outbox_stats",
                new=AsyncMock(
                    side_effect=[
                        OutboxStats(3, NOW - timedelta(seconds=12)),
                        ConnectionError(),
                        OutboxStats(0, None),
                        OutboxStats(2, NOW + timedelta(seconds=10)),
                    ]
                ),
            ) as query,
            patch("packages.observability.metrics.utc_now", return_value=NOW),
        ):
            await metrics._sample_once()
            for _ in range(3):
                assert value(metrics, "blackstart_mqtt_outbox_pending") == 3
                assert value(metrics, "blackstart_telemetry_outbox_oldest_age_seconds") == 12
            assert query.await_count == 1  # Exposition never performs database I/O.
            await metrics._sample_once()
            assert math.isnan(value(metrics, "blackstart_mqtt_outbox_pending"))
            assert value(metrics, "blackstart_metrics_collection_up") == 0
            assert value(metrics, "blackstart_metrics_collection_errors_total") == 1
            assert (
                value(metrics, "blackstart_metrics_last_collection_timestamp_seconds")
                == NOW.timestamp()
            )
            await metrics._sample_once()
            assert value(metrics, "blackstart_mqtt_outbox_pending") == 0
            assert value(metrics, "blackstart_telemetry_outbox_oldest_age_seconds") == 0
            assert value(metrics, "blackstart_metrics_collection_up") == 1
            await metrics._sample_once()
            for _ in range(3):
                assert value(metrics, "blackstart_mqtt_outbox_pending") == 2
                assert math.isnan(value(metrics, "blackstart_telemetry_outbox_oldest_age_seconds"))
                assert value(metrics, "blackstart_metrics_collection_errors_total") == 1
            assert query.await_count == 4
            pipeline.database_health.failed(ConnectionError())
            assert math.isnan(value(metrics, "blackstart_mqtt_outbox_pending"))

    asyncio.run(exercise())


def test_latency_histograms_use_real_origins_bounded_buckets_and_reject_negative_time():
    metrics = ServiceMetrics(TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/blackstart")))
    metrics.observe_ingest(NOW, NOW + timedelta(seconds=0.2))
    metrics.observe_publish(NOW, NOW + timedelta(seconds=2))
    metrics.observe_ingest(NOW, NOW - timedelta(seconds=1))
    metrics.observe_publish(NOW, NOW - timedelta(seconds=1))
    for _ in range(3):
        assert value(metrics, "blackstart_telemetry_ingest_latency_seconds_count") == 1
        assert value(metrics, "blackstart_telemetry_ingest_latency_seconds_sum") == 0.2
        assert value(metrics, "blackstart_telemetry_publish_latency_seconds_sum") == 2
        assert value(metrics, "blackstart_telemetry_latency_invalid_total", stage="ingest") == 1
        assert value(metrics, "blackstart_telemetry_latency_invalid_total", stage="publish") == 1
    buckets = {
        float(item.labels["le"])
        for item in samples(metrics)
        if item.name == "blackstart_telemetry_ingest_latency_seconds_bucket"
    }
    assert buckets == {*LATENCY_BUCKETS, math.inf}
    assert "minus edge-observed UTC" in exposition(metrics)
    assert "minus durable outbox creation UTC" in exposition(metrics)


def test_writer_observes_only_new_successful_commits_after_store_returns():
    async def exercise(inserted):
        pipeline = TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/blackstart"))
        metrics = ServiceMetrics(pipeline)
        pipeline.ingress.put(sample())
        pipeline.ingress.close()
        pipeline.on_ingested = metrics.observe_ingest

        async def store(item):
            assert value(metrics, "blackstart_telemetry_ingest_latency_seconds_count") == 0
            assert item.observed_timestamp == NOW
            return inserted

        with (
            patch.object(pipeline.repository, "initialize", new=AsyncMock()),
            patch.object(pipeline.repository, "pending_count", new=AsyncMock(return_value=0)),
            patch.object(pipeline.repository, "store", new=store),
            patch("packages.telemetry.pipeline.utc_now", return_value=NOW + timedelta(seconds=0.3)),
        ):
            await pipeline._write()
        assert value(metrics, "blackstart_telemetry_ingest_latency_seconds_count") == int(inserted)
        assert value(metrics, "blackstart_telemetry_ingest_latency_seconds_sum") == (
            0.3 if inserted else 0
        )

    asyncio.run(exercise(True))
    asyncio.run(exercise(False))


def test_publish_observes_ack_before_database_mark_and_keeps_original_bytes():
    async def exercise():
        pipeline = TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/blackstart"))
        metrics = ServiceMetrics(pipeline)
        publisher = pipeline.publisher
        publisher.on_published = metrics.observe_publish
        entry = OutboxEntry(1, "original/topic", b"original opaque legacy bytes", NOW)
        client = AsyncMock()

        async def publish(topic, payload, *, qos, retain):
            assert (topic, payload, qos, retain) == (entry.topic, entry.payload, 1, False)
            assert value(metrics, "blackstart_telemetry_publish_latency_seconds_count") == 0

        client.publish.side_effect = publish

        async def mark(item):
            assert item is entry
            assert value(metrics, "blackstart_telemetry_publish_latency_seconds_sum") == 0.4
            raise asyncio.CancelledError()  # Simulate stopping/crashing before durable mark.

        with (
            patch.object(pipeline.repository, "initialize", new=AsyncMock()),
            patch.object(pipeline.repository, "pending", new=AsyncMock(return_value=[entry])),
            patch.object(pipeline.repository, "begin_attempt", new=AsyncMock()),
            patch.object(pipeline.repository, "published", new=mark),
            patch("packages.telemetry.mqtt.utc_now", return_value=NOW + timedelta(seconds=0.4)),
            pytest.raises(asyncio.CancelledError),
        ):
            await publisher._publish(client)
        assert publisher.published_records == 0
        assert value(metrics, "blackstart_telemetry_publish_latency_seconds_count") == 1

    asyncio.run(exercise())


def test_failed_store_and_publish_do_not_create_latency_observations():
    async def exercise():
        pipeline = TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/blackstart"))
        metrics = ServiceMetrics(pipeline)
        pipeline.on_ingested = metrics.observe_ingest
        pipeline.publisher.on_published = metrics.observe_publish
        pipeline.ingress.put(sample())
        with (
            patch.object(pipeline.repository, "initialize", new=AsyncMock()),
            patch.object(pipeline.repository, "pending_count", new=AsyncMock(return_value=0)),
            patch.object(
                pipeline.repository, "store", new=AsyncMock(side_effect=ConnectionError())
            ),
            patch(
                "packages.telemetry.pipeline.asyncio.sleep",
                new=AsyncMock(side_effect=asyncio.CancelledError()),
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            await pipeline._write()
        assert value(metrics, "blackstart_telemetry_ingest_latency_seconds_count") == 0
        assert pipeline.stored_events == 0
        client = AsyncMock()
        client.publish.side_effect = MqttError("broker unavailable")
        with (
            patch.object(pipeline.repository, "initialize", new=AsyncMock()),
            patch.object(
                pipeline.repository,
                "pending",
                new=AsyncMock(
                    return_value=[OutboxEntry(1, "original/topic", b"opaque bytes", NOW)]
                ),
            ),
            patch.object(pipeline.repository, "begin_attempt", new=AsyncMock()),
            patch.object(pipeline.repository, "failed_attempt", new=AsyncMock()),
            patch.object(pipeline.repository, "published", new=AsyncMock()) as mark,
            pytest.raises(MqttError),
        ):
            await pipeline.publisher._publish(client)
        assert value(metrics, "blackstart_telemetry_publish_latency_seconds_count") == 0
        mark.assert_not_awaited()

    asyncio.run(exercise())


def test_unexpected_sampler_failure_is_unknown_and_surfaces_without_retry():
    async def exercise():
        pipeline = TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/blackstart"))
        metrics = ServiceMetrics(pipeline)
        with (
            patch.object(pipeline.repository, "initialize", new=AsyncMock()),
            patch.object(
                pipeline.repository,
                "outbox_stats",
                new=AsyncMock(side_effect=ValueError("invalid stored timestamp")),
            ) as query,
            pytest.raises(ValueError, match="invalid stored timestamp"),
        ):
            await metrics._sample_once()
        assert query.await_count == 1
        assert math.isnan(value(metrics, "blackstart_mqtt_outbox_pending"))
        assert value(metrics, "blackstart_metrics_collection_up") == 0
        assert value(metrics, "blackstart_metrics_collection_errors_total") == 1

    asyncio.run(exercise())


def test_observer_exceptions_are_visible_without_interrupting_commit_or_outbox_mark():
    async def exercise():
        pipeline = TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/blackstart"))
        metrics = ServiceMetrics(pipeline)

        def broken_observer(_origin, _completed):
            raise ValueError("instrumentation broke")

        pipeline.on_ingested = broken_observer
        pipeline.publisher.on_published = broken_observer
        pipeline.ingress.put(sample())
        pipeline.ingress.close()
        with (
            patch.object(pipeline.repository, "initialize", new=AsyncMock()),
            patch.object(pipeline.repository, "pending_count", new=AsyncMock(return_value=0)),
            patch.object(pipeline.repository, "store", new=AsyncMock(return_value=True)),
            patch.object(
                pipeline.repository,
                "outbox_stats",
                new=AsyncMock(return_value=OutboxStats(0, None)),
            ),
        ):
            await metrics._sample_once()
            assert value(metrics, "blackstart_metrics_collection_up") == 1
            await pipeline._write()
        assert pipeline.stored_events == 1
        assert pipeline._current is None
        assert value(metrics, "blackstart_metrics_observer_errors_total", stage="ingest") == 1
        assert value(metrics, "blackstart_metrics_collection_up") == 0
        with (
            patch.object(pipeline.repository, "initialize", new=AsyncMock()),
            patch.object(
                pipeline.repository,
                "pending",
                new=AsyncMock(
                    return_value=[OutboxEntry(1, "original/topic", b"opaque bytes", NOW)]
                ),
            ),
            patch.object(pipeline.repository, "begin_attempt", new=AsyncMock()),
            patch.object(pipeline.repository, "pending_count", new=AsyncMock(return_value=0)),
            patch.object(pipeline.repository, "published", new=AsyncMock()) as mark,
            patch(
                "packages.telemetry.mqtt.asyncio.sleep",
                new=AsyncMock(side_effect=asyncio.CancelledError()),
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            await pipeline.publisher._publish(AsyncMock())
        mark.assert_awaited_once()
        assert pipeline.publisher.published_records == 1
        for _ in range(3):
            assert value(metrics, "blackstart_metrics_observer_errors_total", stage="publish") == 1
            assert value(metrics, "blackstart_telemetry_published_total") == 1

    asyncio.run(exercise())


def test_real_http_endpoint_serves_official_exposition_and_detaches_on_shutdown():
    async def exercise():
        pipeline = TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/blackstart"))
        metrics = ServiceMetrics(pipeline, port=0)
        with (
            patch.object(pipeline.repository, "initialize", new=AsyncMock()),
            patch.object(
                pipeline.repository,
                "outbox_stats",
                new=AsyncMock(return_value=OutboxStats(0, None)),
            ),
        ):
            async with metrics:

                def fetch():
                    with urlopen(f"http://127.0.0.1:{metrics.port}/metrics", timeout=2) as response:
                        assert response.status == 200
                        assert response.headers["Content-Type"].startswith("text/plain")
                        return response.read().decode()

                text = await asyncio.to_thread(fetch)
                families = list(text_string_to_metric_families(text))
                assert any(family.name == "blackstart_telemetry_ingested" for family in families)
                assert pipeline.on_ingested is not None
                assert pipeline.publisher.on_published is not None
                assert value(metrics, "blackstart_service_uptime_seconds") >= 0
                assert value(metrics, "blackstart_service_start_timestamp_seconds") > 0
            assert pipeline.on_ingested is None
            assert pipeline.publisher.on_published is None
            with pytest.raises(OSError):
                await asyncio.to_thread(fetch)
            with pytest.raises(RuntimeError, match="already been used"):
                await metrics.start()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "kwargs",
    [
        {"port": -1},
        {"port": 65536},
        {"port": True},
        {"sample_interval_s": 0.5},
        {"sample_interval_s": math.nan},
    ],
)
def test_exporter_rejects_invalid_bind_and_sampler_settings(kwargs):
    with pytest.raises(ValueError):
        ServiceMetrics(
            TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/blackstart")), **kwargs
        )
