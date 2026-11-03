"""Real PostgreSQL/Mosquitto transactions, reconnects, restart durability and history."""

import ast
import asyncio
import inspect
import json
import os
import signal
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import aiomqtt
import asyncpg
import pytest

from packages.edge.gateway import EdgeGateway
from packages.edge.health import Backoff
from packages.edge.modbus_source import ModbusConfig
from packages.edge.models import (
    EdgeQuality,
    SourceClock,
    SourceMetadata,
    SourceProtocol,
    TelemetryRecord,
)
from packages.edge.opcua_source import OpcUaConfig
from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import DataType
from packages.telemetry.config import DatabaseConfig, MqttConfig, PipelineConfig
from packages.telemetry.health import SinkState
from packages.telemetry.pipeline import TelemetryPipeline
from packages.telemetry.repository import TelemetryRepository
from packages.telemetry.serialization import deserialize, serialize
from services.industrial_protocols.runtime import IndustrialSimulation
from services.telemetry_pipeline.development import (
    Mosquitto,
    Postgres,
    free_port,
    mosquitto_bin,
    postgres_bin,
)


def sample(index=0, **changes):
    at = datetime(2026, 11, 2, tzinfo=UTC) + timedelta(seconds=index)
    record = TelemetryRecord(
        "pump.p101.flow",
        16.0 + index,
        DataType.DOUBLE,
        "kg/s",
        "equipment observation",
        SourceProtocol.OPC_UA,
        "opc.tcp://127.0.0.1:4840/blackstart/",
        datetime(2000, 1, 1, tzinfo=UTC) + timedelta(seconds=index),
        at,
        EdgeQuality.GOOD,
        SourceMetadata("pump.p101.flow", 1, SourceClock.SIMULATION_EPOCH, 0),
        index,
    )
    return replace(record, **changes)


def require(binary):
    try:
        binary()
    except RuntimeError as error:
        if os.environ.get("BLACKSTART_REQUIRE_TELEMETRY_TESTS") == "1":
            pytest.fail(str(error))
        pytest.skip(str(error))


@asynccontextmanager
async def lab(directory):
    require(postgres_bin)
    require(mosquitto_bin)
    db, broker = Postgres(directory / "pg"), Mosquitto(directory / "mqtt")
    retry = Backoff(0.03, 0.1)
    config = DatabaseConfig(db.dsn, timeout_s=0.3, backoff=retry)
    mqtt = MqttConfig(port=broker.port, timeout_s=0.3, backoff=retry)
    repository = TelemetryRepository(config)
    try:
        await db.initialize()
        await broker.start()
        await repository.initialize()
        yield SimpleNamespace(db=db, broker=broker, config=config, mqtt=mqtt, repo=repository)
    finally:
        await repository.close()
        await broker.stop()
        await db.stop()


async def eventually(check, timeout=10):
    async with asyncio.timeout(timeout):
        while True:
            result = check()
            if inspect.isawaitable(result):
                result = await result
            if result:
                return result
            await asyncio.sleep(0.02)


async def messages(client, count):
    result = []
    async with asyncio.timeout(10):
        async for message in client.messages:
            result.append(message)
            if len(result) == count:
                return result


def test_real_broker_mqtt5_json_contract_and_clean_shutdown(tmp_path):
    async def check():
        require(mosquitto_bin)
        broker = Mosquitto(tmp_path / "mqtt")
        await broker.start()
        try:
            async with aiomqtt.Client(
                "127.0.0.1", broker.port, protocol=aiomqtt.ProtocolVersion.V5
            ) as subscriber:
                await subscriber.subscribe("blackstart/v1/telemetry/#", qos=1)
                async with aiomqtt.Client(
                    "127.0.0.1", broker.port, protocol=aiomqtt.ProtocolVersion.V5
                ) as client:
                    from packages.telemetry.topics import topic

                    record = sample()
                    destination = topic(record.canonical_name, record.source_protocol)
                    await client.publish(destination, serialize(record), qos=1, retain=False)
                    received = (await messages(subscriber, 1))[0]
                    assert str(received.topic) == destination
                    assert received.qos == 1 and received.retain is False
                    assert json.loads(received.payload) == record.to_dict()
        finally:
            await broker.stop()
        assert broker.process.returncode == 0

    asyncio.run(check())


def test_real_schema_typed_values_quality_unsigned_status_and_idempotency(tmp_path):
    async def check():
        async with lab(tmp_path) as fixture:
            repository = fixture.repo
            await repository.initialize()
            events = [
                sample(),
                sample(
                    1, data_type=DataType.BOOLEAN, value=False, canonical_name="alarm.loss_of_flow"
                ),
                sample(
                    2, data_type=DataType.STRING, value="RUNNING", canonical_name="pump.p101.state"
                ),
            ]
            events += [
                sample(
                    i + 10,
                    quality=q,
                    value=None,
                    metadata=SourceMetadata(
                        "flow", 2, SourceClock.NOT_PROVIDED, 4294967295, error="unavailable"
                    ),
                    source_timestamp=None,
                )
                for i, q in enumerate(EdgeQuality)
                if q != EdgeQuality.GOOD
            ]
            for record in events:
                assert await repository.store(record)
            assert not await repository.store(
                replace(events[0], sequence=999, observed_timestamp=datetime.now(UTC))
            )
            rows = await repository.pool.fetch("SELECT * FROM telemetry_events ORDER BY id")
            assert len(rows) == len(events) == await repository.pending_count()
            assert type(rows[0]["value_double"]) is float and rows[0]["value_boolean"] is None
            assert type(rows[1]["value_boolean"]) is bool and rows[1]["value_boolean"] is False
            assert rows[2]["value_text"] == "RUNNING"
            assert rows[-1]["raw_status"] == 4294967295
            assert (
                rows[-1]["source_timestamp"] is None and rows[-1]["source_error"] == "unavailable"
            )
            assert (await repository.latest("pump.p101.flow")).record.quality != EdgeQuality.GOOD
            original = sample(
                99, source_timestamp=datetime(2000, 1, 1, tzinfo=timezone(timedelta(hours=5)))
            )
            await repository.store(original)
            assert (await repository.latest("pump.p101.flow")).record == original
        assert repository.pool is None

    asyncio.run(check())


@pytest.mark.parametrize(
    "assignment",
    [
        "value_boolean = TRUE",
        "value_double = NULL",
        "value_double = 'NaN'::float8",
        "value_double = 'Infinity'::float8",
        "data_type = 'String'",
        "quality = 'invented'",
    ],
)
def test_postgres_enforces_typed_and_quality_constraints(tmp_path, assignment):
    async def check():
        async with lab(tmp_path) as fixture:
            await fixture.repo.store(sample())
            with pytest.raises(asyncpg.CheckViolationError):
                await fixture.repo.pool.execute("UPDATE telemetry_events SET " + assignment)

    asyncio.run(check())


def test_transaction_rolls_back_telemetry_if_outbox_insert_fails(tmp_path):
    async def check():
        async with lab(tmp_path) as fixture:
            await fixture.repo.pool.execute("""
                CREATE FUNCTION refuse_outbox() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'acceptance failure'; END $$;
                CREATE TRIGGER reject_outbox BEFORE INSERT ON mqtt_outbox
                    FOR EACH ROW EXECUTE FUNCTION refuse_outbox();
            """)
            with pytest.raises(asyncpg.RaiseError):
                await fixture.repo.store(sample())
            assert await fixture.repo.pool.fetchval("SELECT count(*) FROM telemetry_events") == 0
            assert await fixture.repo.pending_count() == 0
            await fixture.repo.pool.execute("DROP TRIGGER reject_outbox ON mqtt_outbox")
            assert await fixture.repo.store(sample())

    asyncio.run(check())


def test_history_latest_alarm_source_and_outbox_order(tmp_path):
    async def check():
        async with lab(tmp_path) as fixture:
            records = [
                sample(3),
                sample(1),
                sample(
                    2,
                    source_protocol=SourceProtocol.MODBUS_TCP,
                    source_timestamp=None,
                    metadata=SourceMetadata("FC4:0", 1, SourceClock.NOT_PROVIDED),
                ),
                sample(
                    4, canonical_name="alarm.loss_of_flow", data_type=DataType.BOOLEAN, value=True
                ),
            ]
            for record in records:
                await fixture.repo.store(record)
            start, end = sample().observed_timestamp, sample(5).observed_timestamp
            history = await fixture.repo.history("pump.p101.flow", start, end)
            assert [r.record.sequence for r in history] == [1, 2, 3]
            assert (await fixture.repo.latest("pump.p101.flow")).record == records[0]
            assert (await fixture.repo.latest("missing")) is None
            assert len(await fixture.repo.by_source(SourceProtocol.MODBUS_TCP, start, end)) == 1
            assert (
                len(
                    await fixture.repo.history(
                        "pump.p101.flow", start, end, source=SourceProtocol.OPC_UA
                    )
                )
                == 2
            )
            assert (await fixture.repo.recent_alarms(start))[0].record.value is True
            entries = await fixture.repo.pending(10)
            assert [e.id for e in entries] == sorted(e.id for e in entries)
            assert [json.loads(e.payload)["sequence"] for e in entries] == [3, 1, 2, 4]
            assert len(await fixture.repo.pending(2)) == 2

    asyncio.run(check())


def test_pipeline_publishes_committed_payload_and_preserves_dual_sources(tmp_path):
    async def check():
        async with (
            lab(tmp_path) as fixture,
            aiomqtt.Client(
                "127.0.0.1", fixture.broker.port, protocol=aiomqtt.ProtocolVersion.V5
            ) as subscriber,
        ):
            await subscriber.subscribe("blackstart/v1/telemetry/#", qos=1)
            async with TelemetryPipeline(fixture.config, fixture.mqtt) as pipeline:
                run_id = EdgeGateway().source_run_id
                ua = sample(metadata=replace(sample().metadata, source_run_id=run_id))
                mb = sample(
                    source_protocol=SourceProtocol.MODBUS_TCP,
                    source_timestamp=None,
                    metadata=SourceMetadata(
                        "FC4:0", 1, SourceClock.NOT_PROVIDED, source_run_id=run_id
                    ),
                )

                async def records():
                    yield ua
                    yield mb
                    yield ua  # QoS/replay is harmless at ingest.

                await pipeline.consume(records())
                received = await messages(subscriber, 2)
                assert {str(m.topic).split("/")[-1] for m in received} == {"opcua", "modbus"}
                assert {json.loads(m.payload)["event_id"] for m in received} == {
                    ua.event_id,
                    mb.event_id,
                }
                for message in received:
                    expected = ua if str(message.topic).endswith("/opcua") else mb
                    assert bytes(message.payload) == serialize(expected)
                    assert deserialize(bytes(message.payload)) == expected
                    assert json.loads(message.payload)["identity_version"] == 2
                    assert expected.metadata.source_run_id == run_id
                assert all(m.qos == 1 and m.retain is False for m in received)
                await eventually(lambda: pipeline.health.published_records == 2)
                assert pipeline.health.stored_events == 2 and pipeline.health.duplicate_events == 1
                assert pipeline.health.database.last_success and pipeline.health.mqtt.last_success
                assert (
                    len(
                        await fixture.repo.history(
                            "pump.p101.flow",
                            ua.observed_timestamp,
                            ua.observed_timestamp + timedelta(seconds=1),
                        )
                    )
                    == 2
                )
            assert pipeline.repository.pool is None

    asyncio.run(check())


def test_broker_outage_keeps_database_ingest_and_drains_after_reconnect(tmp_path):
    async def check():
        async with (
            lab(tmp_path) as fixture,
            TelemetryPipeline(
                fixture.config, fixture.mqtt, PipelineConfig(publish_interval_s=0.02)
            ) as pipeline,
        ):
            await eventually(lambda: pipeline.health.mqtt.state == SinkState.CONNECTED)
            await fixture.broker.stop()
            await eventually(lambda: pipeline.health.mqtt.failures > 0)
            for index in range(5):
                pipeline.accept(sample(index))
            await eventually(lambda: pipeline.health.stored_events == 5)
            await eventually(lambda: pipeline.health.pending_outbox == 5)
            assert await fixture.repo.pending_count() == 5
            await fixture.broker.start()
            await eventually(lambda: pipeline.health.published_records == 5)
            assert await fixture.repo.pending_count() == 0
            assert pipeline.health.mqtt.connections >= 2

    asyncio.run(check())


def test_database_outage_is_bounded_counted_and_recovers(tmp_path):
    async def check():
        async with (
            lab(tmp_path) as fixture,
            TelemetryPipeline(
                fixture.config,
                fixture.mqtt,
                PipelineConfig(ingress_capacity=3, publish_interval_s=0.02),
            ) as pipeline,
        ):
            pipeline.accept(sample())
            await eventually(lambda: pipeline.health.stored_events == 1)
            await fixture.db.stop()
            pipeline.accept(sample(1))
            await eventually(lambda: pipeline.health.database.failures > 0)
            for index in range(2, 12):
                pipeline.accept(sample(index))
            assert len(pipeline.ingress) <= 3 and pipeline.health.ingress_dropped >= 7
            assert pipeline.health.mqtt.state == SinkState.CONNECTED
            await fixture.db.start()
            await eventually(lambda: len(pipeline.ingress) == 0 and pipeline._current is None)
            await eventually(lambda: pipeline.health.database.state == SinkState.CONNECTED)
            events = await fixture.repo.history(
                "pump.p101.flow", sample().observed_timestamp, sample(20).observed_timestamp
            )
            assert events[-1].record.sequence == 11
            assert len(events) + pipeline.health.ingress_dropped == 12

    asyncio.run(check())


@pytest.mark.parametrize("legacy", [False, True])
def test_outbox_survives_actual_publisher_process_restart(tmp_path, legacy):
    async def check():
        async with lab(tmp_path) as fixture:
            await fixture.broker.stop()
            payload = (Path(__file__).parents[1] / "fixtures/legacy-telemetry-v1.json").read_bytes()
            record = deserialize(payload)
            if not legacy:
                record = replace(
                    record,
                    metadata=replace(record.metadata, source_run_id=EdgeGateway().source_run_id),
                )
            assert await fixture.repo.store(record)
            committed = (await fixture.repo.pending(1))[0]
            environment = {**os.environ, "BLACKSTART_POSTGRES_DSN": fixture.db.dsn}
            args = [
                sys.executable,
                "-m",
                "services.telemetry_pipeline",
                "--outbox-only",
                "--mqtt-port",
                str(fixture.broker.port),
                "--mqtt-retry-initial-s",
                "0.03",
                "--mqtt-retry-cap-s",
                "0.1",
                "--publish-interval-s",
                "0.02",
            ]
            process = await asyncio.create_subprocess_exec(
                *args,
                env=environment,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                line = await asyncio.wait_for(process.stdout.readline(), 10)
                assert b"Telemetry pipeline started" in line
                await asyncio.sleep(0.1)
                assert process.returncode is None
            finally:
                process.send_signal(signal.SIGINT)
                await asyncio.wait_for(process.wait(), 5)
            assert process.returncode == 0 and await fixture.repo.pending_count() == 1
            await fixture.broker.start()
            async with aiomqtt.Client(
                "127.0.0.1", fixture.broker.port, protocol=aiomqtt.ProtocolVersion.V5
            ) as subscriber:
                await subscriber.subscribe("blackstart/v1/telemetry/#", qos=1)
                process = await asyncio.create_subprocess_exec(
                    *args,
                    "--duration-s",
                    "2",
                    env=environment,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    received = (await messages(subscriber, 1))[0]
                    assert bytes(received.payload) == committed.payload == serialize(record)
                    restored = deserialize(bytes(received.payload))
                    assert restored == record
                    assert restored.event_id == record.event_id
                    assert restored.metadata.source_run_id == record.metadata.source_run_id
                    assert restored.identity_version == (1 if legacy else 2)
                    out, error = await asyncio.wait_for(process.communicate(), 10)
                    assert process.returncode == 0, error.decode()
                    assert b"published=1" in out
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
            assert await fixture.repo.pending_count() == 0
            assert await fixture.repo.pool.fetchval("SELECT count(*) FROM telemetry_events") == 1
            assert await fixture.repo.pool.fetchval("SELECT count(*) FROM mqtt_outbox") == 1
            assert (await fixture.repo.latest(record.canonical_name)).record == record

    asyncio.run(check())


def test_shutdown_during_database_outage_is_bounded_and_unconfirmed_loss_counted(tmp_path):
    async def check():
        async with lab(tmp_path) as fixture:
            pipeline = TelemetryPipeline(
                fixture.config, fixture.mqtt, PipelineConfig(drain_timeout_s=0.05)
            )
            await pipeline.start()
            await fixture.db.stop()
            pipeline.accept(sample())
            pipeline.accept(sample(1))
            async with asyncio.timeout(3):
                await pipeline.stop()
            assert pipeline.health.shutdown_unconfirmed == 2
            assert pipeline.repository.pool is None
            assert pipeline.health.mqtt.state == SinkState.DISCONNECTED
            await pipeline.stop()

    asyncio.run(check())


def test_migration_checksum_mismatch_is_not_silently_accepted(tmp_path):
    async def check():
        async with lab(tmp_path) as fixture:
            await fixture.repo.pool.execute("UPDATE schema_migrations SET checksum = 'modified'")
            repository = TelemetryRepository(fixture.config)
            try:
                with pytest.raises(ValueError, match="checksum"):
                    await repository.initialize()
            finally:
                await repository.close()

    asyncio.run(check())


def test_telemetry_package_cannot_bypass_edge_or_issue_plant_commands():
    root = Path(__file__).resolve().parents[2] / "packages" / "telemetry"
    for path in root.glob("*.py"):
        for item in ast.walk(ast.parse(path.read_text())):
            if isinstance(item, ast.ImportFrom):
                module = item.module or ""
                assert not module.startswith(
                    (
                        "packages.physics",
                        "packages.control",
                        "services",
                        "packages.edge.opcua_source",
                        "packages.edge.modbus_source",
                    )
                )
                assert module not in {
                    "packages.protocols.runtime",
                    "packages.protocols.opcua",
                    "packages.protocols.modbus",
                    "packages.edge.gateway",
                }
            if isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute):
                assert not item.func.attr.startswith(("write_", "subscribe", "set_value"))


def test_full_stack_phase1_to_phase5_and_independent_sink_outages():
    require(postgres_bin)
    require(mosquitto_bin)
    from services.telemetry_pipeline.demo import demonstrate

    result = asyncio.run(demonstrate())
    assert result.history_rows >= 2 and result.mqtt_sources == 2
    assert result.mqtt_connections >= 2 and result.database_failures > 0


def test_database_restart_under_concurrent_ingest_and_outbox_queries(tmp_path):
    async def check():
        async with (
            lab(tmp_path) as fixture,
            TelemetryPipeline(
                fixture.config, fixture.mqtt, PipelineConfig(publish_interval_s=0.01)
            ) as pipeline,
        ):

            async def produce():
                for index in range(200):
                    pipeline.accept(sample(index))
                    await asyncio.sleep(0.005)

            producer = asyncio.create_task(produce())
            try:
                await eventually(lambda: pipeline.health.stored_events >= 10)
                for _ in range(2):
                    failures = pipeline.health.database.failures
                    await fixture.db.stop()
                    await eventually(
                        lambda failures=failures: pipeline.health.database.failures > failures
                    )
                    await fixture.db.start()
                    await eventually(lambda: pipeline.health.database.state == SinkState.CONNECTED)
                await producer
                await eventually(
                    lambda: pipeline.health.stored_events + pipeline.health.duplicate_events >= 200
                )
                assert pipeline.health.ingress_dropped == 0
                assert (
                    await fixture.repo.pool.fetchval("SELECT count(*) FROM telemetry_events") == 200
                )
            finally:
                if not producer.done():
                    producer.cancel()
                await asyncio.gather(producer, return_exceptions=True)

    asyncio.run(check())


def test_identical_independent_simulation_runs_persist_without_collision(tmp_path):
    async def check():
        endpoint = f"opc.tcp://127.0.0.1:{free_port()}/blackstart/"
        modbus_port = free_port()
        observed = sample().observed_timestamp

        async def acquire_run():
            # Same deterministic experiment, endpoints, clock and first source generations.
            runtime = ProtocolRuntime()
            runtime.write({"request.run": True})
            simulation = IndustrialSimulation(runtime)
            for _ in range(20):
                simulation.step()
            async with (
                OpcUaServer(runtime, endpoint),
                ModbusServer(runtime, port=modbus_port),
                EdgeGateway(
                    opcua=OpcUaConfig(endpoint, publishing_interval_ms=20, sampling_interval_ms=10),
                    modbus=ModbusConfig(port=modbus_port, polling_interval_s=0.03),
                    clock=lambda: observed,
                ) as gateway,
            ):
                found = {}
                async with asyncio.timeout(10):
                    while len(found) < 2:
                        record = await gateway.next_record()
                        if record.canonical_name == "pump.p101.flow":
                            assert record.quality == EdgeQuality.GOOD
                            found[record.source_protocol] = record
                assert all(
                    r.metadata.source_run_id == gateway.source_run_id for r in found.values()
                )
                return gateway.source_run_id, found

        async with lab(tmp_path) as fixture:
            run_a, observations_a = await acquire_run()
            run_b, observations_b = await acquire_run()
            assert run_a != run_b
            a, b = observations_a[SourceProtocol.OPC_UA], observations_b[SourceProtocol.OPC_UA]
            assert a.value == b.value == 16.0
            assert a.source_timestamp == b.source_timestamp == (
                datetime(2000, 1, 1, tzinfo=UTC) + timedelta(seconds=19)
            )
            assert a.source_endpoint == b.source_endpoint == endpoint
            assert a.observed_timestamp == b.observed_timestamp == observed
            assert a.metadata.generation == b.metadata.generation == 1
            assert a.identity_version == b.identity_version == 2
            assert a.event_id != b.event_id
            for record in (a, b):
                # Removing the new run field reproduces the old collision.
                legacy = replace(record, metadata=replace(record.metadata, source_run_id=None))
                if record is a:
                    old_id = legacy.event_id
                else:
                    assert legacy.event_id == old_id
                assert await fixture.repo.store(record)
            assert await fixture.repo.pool.fetchval("SELECT count(*) FROM telemetry_events") == 2
            assert await fixture.repo.pool.fetchval("SELECT count(*) FROM mqtt_outbox") == 2
            assert not await fixture.repo.store(a)
            assert not await fixture.repo.store(deserialize(serialize(a)))
            assert await fixture.repo.pool.fetchval("SELECT count(*) FROM telemetry_events") == 2
            assert await fixture.repo.pending_count() == 2
            await fixture.repo.close()
            await fixture.repo.initialize()  # Reuse the existing checksummed schema unchanged.
            history = await fixture.repo.history(
                a.canonical_name, observed, observed + timedelta(seconds=1)
            )
            assert [event.record for event in history] == [a, b]
            assert [event.record.event_id for event in history] == [a.event_id, b.event_id]
            assert [event.record.identity_version for event in history] == [2, 2]
            assert [event.record.metadata.source_run_id for event in history] == [run_a, run_b]
            for observations in (observations_a, observations_b):
                ua = observations[SourceProtocol.OPC_UA]
                mb = observations[SourceProtocol.MODBUS_TCP]
                assert ua.metadata.source_run_id == mb.metadata.source_run_id
                assert ua.value == mb.value == 16.0 and ua.event_id != mb.event_id

    asyncio.run(check())
