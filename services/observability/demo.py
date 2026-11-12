"""Finite real-server acceptance through Grafana's query API, plus an optional live lab.

Only this independent development driver owns operator intent. Grafana, Prometheus,
the exporter and acquisition clients receive no runtime or protocol write capability.
"""

import asyncio
import json
import logging
import math
import shutil
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

import asyncpg

from packages.edge.catalog import READ_ONLY_POINTS
from packages.edge.gateway import EdgeGateway
from packages.edge.health import Backoff
from packages.edge.modbus_source import ModbusConfig
from packages.edge.models import EdgeQuality, SourceProtocol
from packages.edge.opcua_source import OpcUaConfig
from packages.observability import ServiceMetrics
from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import TAGS, Access
from packages.telemetry.config import DatabaseConfig, MqttConfig, PipelineConfig
from packages.telemetry.pipeline import TelemetryPipeline
from services.industrial_protocols.runtime import IndustrialSimulation
from services.observability.dashboards import dashboards, latest_sql, query_targets
from services.observability.development import (
    GRAFANA_ROLE,
    Grafana,
    Prometheus,
    api,
    provision_reader,
)
from services.telemetry_pipeline.development import Mosquitto, Postgres, free_port


@dataclass(frozen=True)
class DemoResult:
    dashboards: int
    sql_queries: int
    prometheus_queries: int
    history_rows: int
    permission_denials: int
    source_reconnects: int
    screenshots: int
    ingest_latency_samples: int
    publish_latency_samples: int
    ingest_latency_mean_s: float
    publish_latency_mean_s: float


def objects(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise ValueError("expected JSON object array")
    result: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, dict) or any(not isinstance(k, str) for k in item):
            raise ValueError("expected JSON object")
        result.append({str(k): v for k, v in item.items()})
    return result


def frame_values(response: dict[str, object]) -> list[object]:
    """Flatten Grafana's data frames without inventing a fallback for absent data."""
    results = response.get("results")
    if not isinstance(results, dict):
        raise ValueError("Grafana query response omitted results")
    values: list[object] = []
    for result in results.values():
        if not isinstance(result, dict):
            raise ValueError("invalid Grafana result")
        if result.get("error") or result.get("status", 200) != 200:
            raise RuntimeError(f"Grafana query failed: {result.get('error')}")
        for frame in objects(result.get("frames", [])):
            data = frame.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("values"), list):
                raise ValueError("invalid Grafana data frame")
            for column in data["values"]:
                if not isinstance(column, list):
                    raise ValueError("invalid Grafana frame column")
                values.extend(column)
    return values


async def eventually(check: Callable[[], Awaitable[bool]], *, timeout: float = 20) -> None:
    async with asyncio.timeout(timeout):
        while not await check():
            await asyncio.sleep(0.05)


async def prometheus_value(prometheus: Prometheus, expression: str) -> float:
    response = await api(prometheus.url, "/api/v1/query?query=" + quote(expression, safe=""))
    data = response.get("data")
    if not isinstance(data, dict):
        raise ValueError("Prometheus response omitted data")
    rows = objects(data.get("result"))
    if len(rows) != 1:
        raise ValueError(f"expected one Prometheus series for {expression}: {rows}")
    value = rows[0].get("value")
    if not isinstance(value, list) or len(value) != 2 or not isinstance(value[1], str):
        raise ValueError("invalid Prometheus sample")
    return float(value[1])


async def metric_is(prometheus: Prometheus, expression: str, expected: float) -> None:
    async def check() -> bool:
        try:
            return await prometheus_value(prometheus, expression) == expected
        except ValueError:
            return False

    await eventually(check)


async def grafana_query(
    grafana: Grafana, target: dict[str, object], *, end_ms: int | None = None
) -> dict[str, object]:
    end_ms = int(datetime.now(UTC).timestamp() * 1000) if end_ms is None else end_ms
    # Interval/range variables are normally interpolated by Grafana's browser.
    # SQL timeFilter/timeTo/timeGroupAlias macros still execute in the real server.
    query = dict(target)
    for name in ("rawSql", "expr"):
        value = query.get(name)
        if isinstance(value, str):
            query[name] = (
                value.replace("$__rate_interval", "4s")
                .replace("$__interval", "1s")
                .replace("$__range", "5m")
            )
    return await api(
        grafana.url,
        "/api/ds/query",
        {
            "from": str(end_ms - 300_000),
            "to": str(end_ms),
            "queries": [{**query, "intervalMs": 1000, "maxDataPoints": 10000}],
            "scopedVars": {"__interval": {"text": "1s", "value": "1s"}},
        },
    )


async def validate_panels(grafana: Grafana, *, require_data: bool = False) -> tuple[int, int]:
    sql, prom = 0, 0
    for uid, panel_id, target in query_targets():
        try:
            values = frame_values(await grafana_query(grafana, target))
            if require_data and not values:
                # Scrapes and Grafana range evaluation do not start on the same boundary.
                # Wait for real rows and surface query errors immediately.
                async with asyncio.timeout(8):
                    while not values:
                        await asyncio.sleep(0.25)
                        values = frame_values(await grafana_query(grafana, target))
        except Exception as error:
            raise RuntimeError(f"dashboard {uid} panel {panel_id} failed") from error
        sql += "rawSql" in target
        prom += "expr" in target
    assert sql > 0 and prom > 0
    return sql, prom


async def latency_stats(prometheus: Prometheus) -> tuple[int, int, float, float]:
    names = (
        "blackstart_telemetry_ingest_latency_seconds",
        "blackstart_telemetry_publish_latency_seconds",
    )

    async def populated() -> bool:
        try:
            return all([await prometheus_value(prometheus, name + "_count") > 0 for name in names])
        except ValueError:
            return False

    await eventually(populated)
    counts = [await prometheus_value(prometheus, name + "_count") for name in names]
    means = [await prometheus_value(prometheus, f"{name}_sum / {name}_count") for name in names]
    assert all(math.isfinite(value) and value > 0 and value.is_integer() for value in counts)
    assert all(math.isfinite(value) and value >= 0 for value in means)
    return int(counts[0]), int(counts[1]), means[0], means[1]


async def panel_values(
    grafana: Grafana, uid: str, title: str, *, end_ms: int | None = None
) -> list[object]:
    document = dashboards()[uid]
    panel = next(p for p in objects(document["panels"]) if p["title"] == title)
    values: list[object] = []
    for target in objects(panel["targets"]):
        values.extend(frame_values(await grafana_query(grafana, target, end_ms=end_ms)))
    return values


async def reader_permissions(database: Postgres, password: str) -> int:
    connection = await asyncpg.connect(
        host="127.0.0.1",
        port=database.port,
        database="postgres",
        user=GRAFANA_ROLE,
        password=password,
    )
    try:
        assert await connection.fetchval("SELECT count(*) FROM blackstart.telemetry_events") > 0
        # Prove ACLs, even after removing the role's additional read-only default.
        await connection.execute("SET default_transaction_read_only = off")
        denied = 0
        for statement in (
            "SELECT * FROM blackstart.mqtt_outbox LIMIT 1",
            "SELECT * FROM blackstart.schema_migrations",
            "INSERT INTO blackstart.telemetry_events (event_id) VALUES ('forbidden')",
            "UPDATE blackstart.telemetry_events SET value_double=0",
            "DELETE FROM blackstart.telemetry_events",
            "TRUNCATE blackstart.telemetry_events",
            "CREATE TABLE blackstart.forbidden (id int)",
            "CREATE TEMP TABLE forbidden (id int)",
            "CREATE ROLE forbidden",
            "SET ROLE blackstart",
        ):
            try:
                await connection.execute(statement)
            except asyncpg.InsufficientPrivilegeError:
                denied += 1
            else:
                raise AssertionError("Grafana role was permitted: " + statement)
        flags = await connection.fetchrow(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls "
            "FROM pg_roles WHERE rolname=current_user"
        )
        assert flags is not None and not any(flags.values())
        return denied
    finally:
        await connection.close()


async def capture(grafana: Grafana, destination: Path) -> int:
    # Browser is required when screenshots are requested; no placeholder fallback.
    from playwright.async_api import async_playwright, expect

    destination.mkdir(parents=True, exist_ok=True)
    # Pin browser queries and reference queries to the same completed UTC second.
    # A moving range can compare a rendered GOOD value with a later source failure.
    end_ms = (int(datetime.now(UTC).timestamp()) - 1) * 1000
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 1600, "height": 1100})
            page_errors: list[str] = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            for uid, document in dashboards().items():
                panels = objects(document["panels"])
                await page.goto(
                    grafana.url + f"/d/{uid}?from={end_ms - 300_000}&to={end_ms}&refresh=&kiosk",
                    wait_until="domcontentloaded",
                )
                # Grafana lazily mounts panels outside the scrolling viewport. Visit
                # each real panel before expanding the viewport for a complete image.
                for panel in panels:
                    title = str(panel["title"])
                    container = page.get_by_role("region", name=title, exact=True)
                    heading = container.get_by_role("heading", name=title, exact=True)
                    await heading.wait_for(timeout=30_000)
                    await heading.scroll_into_view_if_needed()
                    await page.wait_for_timeout(150)
                    await page.wait_for_function(
                        "!document.querySelector('[data-testid*=\"Panel loading bar\"]')"
                    )
                    # Query success alone cannot prove that a stat renders text:
                    # Grafana's default reducer selects numeric fields only.
                    if panel["type"] == "stat" and "rawSql" in objects(panel["targets"])[0]:
                        expected = await panel_values(grafana, uid, title, end_ms=end_ms)
                        if len(expected) != 1 or not isinstance(expected[0], str):
                            continue
                        await expect(container.get_by_text(expected[0], exact=True)).to_be_visible()

                bottom = max(
                    int(grid["y"]) + int(grid["h"])
                    for panel in panels
                    if isinstance((grid := panel.get("gridPos")), dict)
                )
                await page.set_viewport_size({"width": 1600, "height": bottom * 40 + 250})
                await page.get_by_text(
                    str(panels[0]["title"]), exact=True
                ).first.scroll_into_view_if_needed()
                await page.wait_for_function(
                    "!document.querySelector('[data-testid*=\"Panel loading bar\"]')"
                )
                assert not page_errors, "Grafana browser rendering failed: " + "; ".join(
                    page_errors
                )
                await page.screenshot(path=str(destination / f"{uid}.png"), full_page=True)
        finally:
            await browser.close()
    return len(dashboards())


async def _cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def demonstrate(*, serve: bool = False, screenshots: Path | None = None) -> DemoResult:
    with TemporaryDirectory(prefix="blackstart-phase6-") as temporary:
        root = Path(temporary)
        database, broker = Postgres(root / "pg"), Mosquitto(root / "mqtt")
        async with AsyncExitStack() as stack:
            if screenshots is not None:
                screenshots.mkdir(parents=True, exist_ok=True)

                def save_logs() -> None:
                    for source in root.rglob("*.log"):
                        destination = screenshots / "logs" / source.relative_to(root)
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source, destination)

                # Registered first, so logs survive both success and failed acceptance
                # after all owned server processes have stopped.
                stack.callback(save_logs)
            await database.initialize()
            stack.push_async_callback(database.stop)
            await broker.start()
            stack.push_async_callback(broker.stop)
            runtime = ProtocolRuntime()
            runtime.write({"request.run": True})
            simulation = IndustrialSimulation(runtime)
            for _ in range(20):
                simulation.step()
            intent = {
                n: runtime.snapshot()[n] for n, d in TAGS.items() if d.access == Access.READ_WRITE
            }
            ua = OpcUaServer(runtime, f"opc.tcp://127.0.0.1:{free_port()}/blackstart/")
            await ua.start()

            # Resolve the current instance on cleanup after a stop/recreated lifecycle.
            async def stop_ua() -> None:
                await ua.stop()

            stack.push_async_callback(stop_ua)
            mb = ModbusServer(runtime, port=free_port())
            await mb.start()
            stack.push_async_callback(mb.stop)

            ua_online = True

            async def simulate() -> None:
                while True:
                    simulation.step()
                    if ua_online:
                        await ua.publish_snapshot(runtime.snapshot())
                    await asyncio.sleep(0.1)

            simulation_task = asyncio.create_task(simulate())
            stack.push_async_callback(_cancel, simulation_task)
            retry = Backoff(0.05, 0.2)
            pipeline = TelemetryPipeline(
                DatabaseConfig(database.dsn, timeout_s=0.5, backoff=retry),
                MqttConfig(port=broker.port, timeout_s=0.5, backoff=retry),
                PipelineConfig(ingress_capacity=512, publish_interval_s=0.03),
            )
            await pipeline.start()
            stack.push_async_callback(pipeline.stop)
            # start() schedules workers; provisioning needs the committed schema now.
            await pipeline.repository.initialize()
            password = "local-read-only-" + root.name
            await provision_reader(database.dsn, password, isolated=True)
            gateway = EdgeGateway(
                opcua=OpcUaConfig(
                    ua.endpoint,
                    publishing_interval_ms=50,
                    sampling_interval_ms=50,
                    timeout_s=0.5,
                    watchdog_s=0.1,
                    backoff=retry,
                ),
                modbus=ModbusConfig(port=mb.port, polling_interval_s=0.1, backoff=retry),
            )
            await gateway.start()
            stack.push_async_callback(gateway.stop)
            consumer = asyncio.create_task(pipeline.consume(gateway.records()))
            stack.push_async_callback(_cancel, consumer)
            metrics = ServiceMetrics(pipeline, gateway, port=0, sample_interval_s=1.0)
            await metrics.start()
            stack.push_async_callback(metrics.stop)
            prometheus = Prometheus(root / "prometheus", metrics.port)
            await prometheus.start()
            stack.push_async_callback(prometheus.stop)
            grafana = Grafana(
                root / "grafana",
                postgres_port=database.port,
                password=password,
                prometheus_url=prometheus.url,
            )
            await grafana.start()
            stack.push_async_callback(grafana.stop)

            async def stored() -> bool:
                return pipeline.health.stored_events >= 60

            await eventually(stored)
            await metric_is(prometheus, 'up{job="blackstart-telemetry"}', 1)
            await metric_is(prometheus, 'up{job="prometheus"}', 1)
            for protocol in ("opcua", "modbus"):
                await metric_is(
                    prometheus, f'blackstart_edge_source_up{{protocol="{protocol}"}}', 1
                )
            for name in ("postgres", "mqtt"):
                await metric_is(prometheus, f"blackstart_{name}_up", 1)
            for uid in dashboards():
                response = await api(grafana.url, "/api/dashboards/uid/" + uid)
                assert isinstance(response.get("dashboard"), dict)
            await latency_stats(prometheus)
            sql, prom = await validate_panels(grafana, require_data=True)
            denials = await reader_permissions(database, password)
            print(f"GRAFANA: 4 provisioned dashboards; {sql} SQL + {prom} PromQL queries executed")
            print(
                f"DATASOURCE: typed history SELECT succeeds; {denials} write/admin/outbox denials"
            )
            for title, expected in (
                ("Applied CHWS setpoint", 7.0),
                ("Pump final command", 80.0),
                ("External heat load", 300.0),
            ):
                values = await panel_values(grafana, "blackstart-plant", title)
                assert len(values) == 1
                value = values[0]
                assert isinstance(value, int | float) and not isinstance(value, bool)
                assert math.isfinite(value) and abs(value - expected) < 0.005
            for title, expected_state in (
                ("P-101 state", "RUNNING"),
                ("CH-01 state", "RUNNING"),
                ("Applied control mode", "AUTO"),
            ):
                assert await panel_values(grafana, "blackstart-plant", title) == [expected_state]
            temperatures = await panel_values(grafana, "blackstart-plant", "CHWS temperature")
            assert len(temperatures) == 1
            temperature = temperatures[0]
            assert isinstance(temperature, int | float) and not isinstance(temperature, bool)
            assert math.isfinite(temperature) and 0 < temperature < 30

            # Current value and units travel through the real datasource.
            flow: dict[str, object] = {
                "refId": "A",
                "datasource": {
                    "uid": "blackstart-postgres",
                    "type": "grafana-postgresql-datasource",
                },
                "format": "table",
                "rawSql": "SELECT value_double, engineering_unit, source_protocol "
                "FROM (SELECT DISTINCT ON (source_protocol) * FROM blackstart.telemetry_events "
                "WHERE canonical_name='pump.p101.flow' AND quality='GOOD' "
                "ORDER BY source_protocol, observed_timestamp DESC, id DESC) latest",
            }
            flow_values = frame_values(await grafana_query(grafana, flow))
            numbers = [
                v for v in flow_values if isinstance(v, int | float) and not isinstance(v, bool)
            ]
            assert len(numbers) == 2 and flow_values.count("kg/s") == 2
            assert all(abs(value - 16) < 0.005 for value in numbers)
            assert {"OPC_UA", "MODBUS_TCP"} <= set(v for v in flow_values if isinstance(v, str))
            # UA StatusValue subscriptions do not republish constant pump flow each scan.
            # Its old observation remains valid while session health stays connected.
            age_query = {
                **flow,
                "rawSql": "SELECT EXTRACT(EPOCH FROM clock_timestamp()-max(observed_timestamp)) "
                "::double precision AS age FROM blackstart.telemetry_events "
                "WHERE canonical_name='pump.p101.flow' AND source_protocol='OPC_UA'",
            }
            ages = frame_values(await grafana_query(grafana, age_query))
            assert any(
                isinstance(v, int | float) and not isinstance(v, bool) and v > 1 for v in ages
            )
            assert (
                await prometheus_value(prometheus, 'blackstart_edge_source_up{protocol="opcua"}')
                == 1
            )
            print("FRESHNESS: stable UA signal has an older observation while source is healthy")

            await broker.stop()

            async def queued() -> bool:
                return (
                    pipeline.health.mqtt.failures > 0
                    and await pipeline.repository.pending_count() > 0
                )

            await eventually(queued)
            await metric_is(prometheus, "blackstart_mqtt_up", 0)
            assert await prometheus_value(prometheus, "blackstart_postgres_up") == 1

            async def backlog_observed() -> bool:
                return (
                    await prometheus_value(prometheus, "blackstart_mqtt_outbox_pending") > 0
                    and await prometheus_value(
                        prometheus, "blackstart_telemetry_outbox_oldest_age_seconds"
                    )
                    > 0
                )

            await eventually(backlog_observed)
            checkpoint = (await pipeline.repository.pending(1024))[-1].id
            await broker.start()
            await metric_is(prometheus, "blackstart_mqtt_up", 1)

            async def drained() -> bool:
                entries = await pipeline.repository.pending(1)
                return not entries or entries[0].id > checkpoint

            await eventually(drained)
            print("MQTT OUTAGE: PostgreSQL remains healthy, durable backlog reconnects and drains")

            before, clock = pipeline.health.database.failures, simulation.clock.now_s
            await database.stop()
            await metric_is(prometheus, "blackstart_postgres_up", 0)
            await metric_is(prometheus, "blackstart_metrics_collection_up", 0)
            assert math.isnan(await prometheus_value(prometheus, "blackstart_mqtt_outbox_pending"))
            assert pipeline.health.database.failures > before and simulation.clock.now_s > clock
            await database.start()
            await metric_is(prometheus, "blackstart_postgres_up", 1)
            await metric_is(prometheus, "blackstart_metrics_collection_up", 1)
            print(
                "POSTGRES OUTAGE: unavailable collection differs from zero backlog; plant continues"
            )

            await mb.stop()
            await metric_is(prometheus, 'blackstart_edge_source_up{protocol="modbus"}', 0)
            assert (
                await prometheus_value(prometheus, 'blackstart_edge_source_up{protocol="opcua"}')
                == 1
            )
            await mb.start()
            await metric_is(prometheus, 'blackstart_edge_source_up{protocol="modbus"}', 1)
            ua_online = False
            outage_started = datetime.now(UTC)
            await ua.stop()
            await metric_is(prometheus, 'blackstart_edge_source_up{protocol="opcua"}', 0)
            assert (
                await prometheus_value(prometheus, 'blackstart_edge_source_up{protocol="modbus"}')
                == 1
            )
            # Source health is emitted before queued observations commit. Wait for
            # the historian boundary before testing Grafana's bad-data presentation.
            async def outage_persisted() -> bool:
                for name in READ_ONLY_POINTS:
                    event = await pipeline.repository.latest(name, source=SourceProtocol.OPC_UA)
                    if (
                        event is None
                        or event.record.quality != EdgeQuality.COMMUNICATION_ERROR
                        or event.record.observed_timestamp < outage_started
                    ):
                        return False
                return True

            await eventually(outage_persisted)
            bad_values = await panel_values(grafana, "blackstart-plant", "CHWS temperature")
            assert bad_values == [None]
            safety_values = await panel_values(
                grafana, "blackstart-plant", "Current safety conditions"
            )
            assert "UNKNOWN" in safety_values and "SATISFIED" not in safety_values
            permissive = {
                **flow,
                "rawSql": latest_sql(
                    "permissive.chiller.minimum_flow", "Minimum flow", kind="permissive"
                ),
            }
            assert frame_values(await grafana_query(grafana, permissive)) == ["UNKNOWN"]
            # asyncua servers own one initialized address space per lifecycle.
            ua = OpcUaServer(runtime, ua.endpoint)
            await ua.start()
            ua_online = True
            await metric_is(prometheus, 'blackstart_edge_source_up{protocol="opcua"}', 1)
            assert intent == {n: runtime.snapshot()[n] for n in intent}
            assert not simulation_task.done() and not consumer.done()
            await validate_panels(grafana, require_data=True)
            ingest_count, publish_count, ingest_mean, publish_mean = await latency_stats(prometheus)
            print(
                "SOURCE OUTAGES: independent Modbus/UA failure and recovery; bad value remains null"
            )
            print(
                "AUTHORITY: all six operator request fields unchanged by observability and outages"
            )

            history = await pipeline.repository.history(
                "pump.p101.flow", datetime.fromtimestamp(0, UTC), datetime.now(UTC), limit=10000
            )
            assert {event.record.source_protocol for event in history} == set(SourceProtocol)
            captured = 0 if screenshots is None else await capture(grafana, screenshots)
            result = DemoResult(
                len(dashboards()),
                sql,
                prom,
                len(history),
                denials,
                sum(s.reconnect_count for s in gateway.health.values()),
                captured,
                ingest_count,
                publish_count,
                ingest_mean,
                publish_mean,
            )
            if screenshots is not None:
                (screenshots / "acceptance.json").write_text(
                    json.dumps(asdict(result), indent=2) + "\n"
                )
            print("PASS: " + json.dumps(asdict(result)), flush=True)
            if serve:
                print(
                    f"Grafana {grafana.url} | Prometheus {prometheus.url} | Ctrl+C stops this lab",
                    flush=True,
                )
                await asyncio.Event().wait()
            return result


def main() -> None:
    logging.basicConfig(level=logging.CRITICAL)
    asyncio.run(demonstrate())


if __name__ == "__main__":
    main()
