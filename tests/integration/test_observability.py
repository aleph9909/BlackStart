"""Real Grafana/Prometheus provisioning and full Phase 1-6 read-only acceptance."""

import asyncio
import math
import os

import asyncpg
import pytest

from packages.edge.gateway import EdgeGateway
from packages.observability import ServiceMetrics
from packages.telemetry.config import DatabaseConfig, MqttConfig
from packages.telemetry.pipeline import TelemetryPipeline
from packages.telemetry.repository import TelemetryRepository
from services.observability.dashboards import dashboards, query_targets
from services.observability.demo import (
    demonstrate,
    frame_values,
    grafana_query,
    metric_is,
    prometheus_value,
)
from services.observability.development import (
    Grafana,
    Prometheus,
    api,
    grafana_bin,
    prometheus_bin,
    provision_reader,
)
from services.telemetry_pipeline.development import Postgres, mosquitto_bin, postgres_bin


def require(binary):
    try:
        binary()
    except RuntimeError as error:
        if os.environ.get("BLACKSTART_REQUIRE_OBSERVABILITY_TESTS") == "1":
            pytest.fail(str(error))
        pytest.skip(str(error))


def test_native_grafana_provisions_four_dashboards_and_executes_prometheus_queries(tmp_path):
    require(grafana_bin)
    require(prometheus_bin)

    async def check():
        prometheus = Prometheus(tmp_path / "prometheus", 65534)
        await prometheus.start()
        grafana = Grafana(
            tmp_path / "grafana",
            postgres_port=65533,
            password="unused-no-database",
            prometheus_url=prometheus.url,
        )
        try:
            await grafana.start()
            await metric_is(prometheus, 'up{job="prometheus"}', 1)
            for uid in dashboards():
                response = await api(grafana.url, "/api/dashboards/uid/" + uid)
                assert response["dashboard"]["uid"] == uid
                assert response["meta"]["provisioned"] is True
                assert response["meta"]["canSave"] is False
            queries = 0
            for _uid, _panel, target in query_targets():
                if "expr" in target:
                    frame_values(await grafana_query(grafana, target))
                    queries += 1
            assert queries >= 20
        finally:
            await grafana.stop()
            await prometheus.stop()

    asyncio.run(check())


def test_real_prometheus_scrapes_exporter_and_preserves_unknown_outbox(tmp_path):
    require(prometheus_bin)

    async def check():
        pipeline = TelemetryPipeline(
            DatabaseConfig("postgresql://blackstart@127.0.0.1:1/postgres", timeout_s=0.2),
            MqttConfig(),
        )
        metrics = ServiceMetrics(pipeline, EdgeGateway(), port=0)
        await metrics.start()
        prometheus = Prometheus(tmp_path / "prometheus", metrics.port)
        try:
            await prometheus.start()
            await metric_is(prometheus, 'up{job="blackstart-telemetry"}', 1)
            await metric_is(prometheus, "blackstart_postgres_up", 0)
            await metric_is(prometheus, "blackstart_metrics_collection_up", 0)
            assert math.isnan(await prometheus_value(prometheus, "blackstart_mqtt_outbox_pending"))
        finally:
            await prometheus.stop()
            await metrics.stop()
            await pipeline.repository.close()

    asyncio.run(check())


def test_full_phase1_through_phase6_real_queries_outages_and_read_only_role():
    for binary in (postgres_bin, mosquitto_bin, grafana_bin, prometheus_bin):
        require(binary)
    result = asyncio.run(demonstrate())
    assert result.dashboards == 4
    assert result.sql_queries > 30 and result.prometheus_queries > 20
    assert result.history_rows >= 2
    assert result.permission_denials == 10
    assert result.source_reconnects >= 2
    assert result.ingest_latency_samples > 0 and result.publish_latency_samples > 0
    assert math.isfinite(result.ingest_latency_mean_s) and result.ingest_latency_mean_s >= 0
    assert math.isfinite(result.publish_latency_mean_s) and result.publish_latency_mean_s >= 0


def test_reader_provisioning_refuses_existing_role_membership_or_object_ownership(tmp_path):
    require(postgres_bin)

    async def check():
        database = Postgres(tmp_path / "postgres")
        repository = TelemetryRepository(DatabaseConfig(database.dsn))
        await database.initialize()
        try:
            await repository.initialize()
            await provision_reader(database.dsn, "test-password", isolated=True)
            await provision_reader(database.dsn, "test-password", isolated=True)
            connection = await asyncpg.connect(database.dsn)
            try:
                await connection.execute("CREATE ROLE unrelated")
                await connection.execute("GRANT unrelated TO blackstart_grafana")
                with pytest.raises(ValueError, match="memberships or owns objects"):
                    await provision_reader(database.dsn, "test-password")
                assert await connection.fetchval(
                    "SELECT pg_has_role('blackstart_grafana','unrelated','MEMBER')"
                )
                await connection.execute("REVOKE unrelated FROM blackstart_grafana")
                await connection.execute("CREATE SCHEMA owned AUTHORIZATION blackstart_grafana")
                with pytest.raises(ValueError, match="memberships or owns objects"):
                    await provision_reader(database.dsn, "test-password")
                assert await connection.fetchval("SELECT to_regnamespace('owned') IS NOT NULL")
                await connection.execute("DROP SCHEMA owned")
                await provision_reader(database.dsn, "test-password")
                for grant, revoke in (
                    (
                        "GRANT SELECT ON blackstart.mqtt_outbox TO PUBLIC",
                        "REVOKE SELECT ON blackstart.mqtt_outbox FROM PUBLIC",
                    ),
                    (
                        "GRANT UPDATE ON blackstart.telemetry_events TO PUBLIC",
                        "REVOKE UPDATE ON blackstart.telemetry_events FROM PUBLIC",
                    ),
                ):
                    await connection.execute(grant)
                    with pytest.raises(ValueError, match="PUBLIC privileges"):
                        await provision_reader(database.dsn, "test-password")
                    # Refusing setup must preserve the existing PUBLIC policy.
                    privilege = "SELECT" if "mqtt_outbox" in grant else "UPDATE"
                    table = "mqtt_outbox" if privilege == "SELECT" else "telemetry_events"
                    assert await connection.fetchval(
                        "SELECT has_table_privilege('blackstart_grafana',$1,$2)",
                        "blackstart." + table,
                        privilege,
                    )
                    await connection.execute(revoke)
                await provision_reader(database.dsn, "test-password")
            finally:
                await connection.close()
        finally:
            await repository.close()
            await database.stop()

    asyncio.run(check())
