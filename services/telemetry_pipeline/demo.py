"""Real Phase 1-5 acceptance with disposable PostgreSQL/Mosquitto and both sink outages."""

import asyncio
import json
import logging
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import aiomqtt

from packages.edge.gateway import EdgeGateway
from packages.edge.health import Backoff
from packages.edge.modbus_source import ModbusConfig
from packages.edge.models import SourceProtocol
from packages.edge.opcua_source import OpcUaConfig
from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import TAGS, Access
from packages.telemetry.config import DatabaseConfig, MqttConfig, PipelineConfig
from packages.telemetry.health import SinkState
from packages.telemetry.pipeline import TelemetryPipeline
from services.industrial_protocols.runtime import IndustrialSimulation
from services.telemetry_pipeline.development import Mosquitto, Postgres, free_port


@dataclass(frozen=True)
class DemoResult:
    history_rows: int
    mqtt_sources: int
    mqtt_connections: int
    database_failures: int
    ingress_dropped: int


async def _cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def demonstrate() -> DemoResult:
    with TemporaryDirectory(prefix="blackstart-phase5-") as temporary:
        root = Path(temporary)
        database, broker = Postgres(root / "pg"), Mosquitto(root / "mqtt")
        async with AsyncExitStack() as stack:
            await database.initialize()
            stack.push_async_callback(database.stop)
            await broker.start()
            stack.push_async_callback(broker.stop)
            # Independent demo/operator intent. Neither edge nor telemetry receives runtime.
            runtime = ProtocolRuntime()
            runtime.write({"request.run": True})
            simulation = IndustrialSimulation(runtime)
            for _ in range(20):
                simulation.step()
            intent = {
                n: runtime.snapshot()[n] for n, d in TAGS.items() if d.access == Access.READ_WRITE
            }
            endpoint = f"opc.tcp://127.0.0.1:{free_port()}/blackstart/"
            ua = await stack.enter_async_context(OpcUaServer(runtime, endpoint))
            mb_port = free_port()
            await stack.enter_async_context(ModbusServer(runtime, port=mb_port))
            simulation_task = asyncio.create_task(
                simulation.run(pace_s=1.0, publish_snapshot=ua.publish_snapshot)
            )
            stack.push_async_callback(_cancel, simulation_task)
            retry = Backoff(0.05, 0.2)
            pipeline = TelemetryPipeline(
                DatabaseConfig(database.dsn, timeout_s=0.5, backoff=retry),
                MqttConfig(port=broker.port, timeout_s=0.5, backoff=retry),
                PipelineConfig(ingress_capacity=512, publish_interval_s=0.03),
            )
            await pipeline.start()
            stack.push_async_callback(pipeline.stop)
            gateway = EdgeGateway(
                opcua=OpcUaConfig(endpoint),
                modbus=ModbusConfig(port=mb_port),
            )
            # Subscribe before acquisition emits its initial flow observations.
            sources = set()
            async with aiomqtt.Client(
                "127.0.0.1", broker.port, protocol=aiomqtt.ProtocolVersion.V5
            ) as subscriber:
                await subscriber.subscribe("blackstart/v1/telemetry/#", qos=1)
                await gateway.start()
                stack.push_async_callback(gateway.stop)
                consumer = asyncio.create_task(pipeline.consume(gateway.records()))
                stack.push_async_callback(_cancel, consumer)
                async with asyncio.timeout(15):
                    async for message in subscriber.messages:
                        payload = json.loads(message.payload)
                        if (
                            payload["canonical_name"] == "pump.p101.flow"
                            and payload["quality"] == "GOOD"
                        ):
                            assert abs(payload["value"] - 16.0) <= 0.005
                            assert (payload["source_timestamp"] is None) == (
                                payload["source_protocol"] == "MODBUS_TCP"
                            )
                            sources.add(payload["source_protocol"])
                            print(
                                f"EDGE -> POSTGRES -> MQTT: {payload['source_protocol']} "
                                "pump.p101.flow=16.00 kg/s GOOD"
                            )
                            if len(sources) == 2:
                                break

            await broker.stop()
            before, clock = pipeline.health.stored_events, simulation.clock.now_s
            async with asyncio.timeout(10):
                while (
                    pipeline.health.mqtt.failures == 0
                    or pipeline.health.stored_events < before + 5
                    or simulation.clock.now_s <= clock
                ):
                    await asyncio.sleep(0.02)
            pending = await pipeline.repository.pending_count()
            assert pending > 0 and simulation.clock.now_s > clock
            print(
                f"BROKER OFFLINE: database storing, outbox pending={pending}; plant and edge alive"
            )
            checkpoint = (await pipeline.repository.pending(1024))[-1].id
            await broker.start()
            async with asyncio.timeout(15):
                while True:
                    pending_entries = await pipeline.repository.pending(1)
                    if pipeline.health.mqtt.state == SinkState.CONNECTED and (
                        not pending_entries or pending_entries[0].id > checkpoint
                    ):
                        break
                    await asyncio.sleep(0.02)
            print(
                "BROKER ONLINE: publisher reconnected; committed backlog through "
                f"outbox ID {checkpoint} drained while live ingestion continues"
            )

            await database.stop()
            before, clock = pipeline.health.stored_events, simulation.clock.now_s
            async with asyncio.timeout(10):
                while (
                    pipeline.health.database.failures == 0
                    or len(pipeline.ingress) == 0
                    or simulation.clock.now_s <= clock
                ):
                    await asyncio.sleep(0.02)
            assert simulation.clock.now_s > clock
            print(
                f"POSTGRES OFFLINE: bounded ingress={len(pipeline.ingress)}; plant and edge alive"
            )
            await database.start()
            async with asyncio.timeout(15):
                while pipeline.health.stored_events <= before + 5 or len(pipeline.ingress) != 0:
                    await asyncio.sleep(0.02)
            print(
                "POSTGRES ONLINE: queued records persisted; "
                f"ingress drops={pipeline.health.ingress_dropped}"
            )
            now = datetime.now(UTC)
            history = await pipeline.repository.history(
                "pump.p101.flow", now - timedelta(minutes=5), now
            )
            assert {event.record.source_protocol for event in history} == set(SourceProtocol)
            assert intent == {n: runtime.snapshot()[n] for n in intent}
            assert not simulation_task.done() and not consumer.done()
            print(
                f"QUERY: last five minutes pump.p101.flow -> {len(history)} rows, "
                "both protocols distinct"
            )
            print(
                "PASS: real Phase 1-5 ingestion, durable history, "
                "MQTT distribution and independent sink recovery"
            )
            return DemoResult(
                len(history),
                len(sources),
                pipeline.health.mqtt.connections,
                pipeline.health.database.failures,
                pipeline.health.ingress_dropped,
            )


def main() -> None:
    logging.basicConfig(level=logging.CRITICAL)
    asyncio.run(demonstrate())


if __name__ == "__main__":
    main()
