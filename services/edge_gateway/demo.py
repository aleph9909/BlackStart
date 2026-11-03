"""Full real-network acquisition and independent server restart acceptance demo."""

import argparse
import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass

from packages.edge.gateway import EdgeGateway
from packages.edge.health import Backoff
from packages.edge.modbus_source import ModbusConfig
from packages.edge.models import EdgeQuality, SourceProtocol, TelemetryRecord
from packages.edge.opcua_source import OpcUaConfig
from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from services.industrial_protocols.runtime import IndustrialSimulation


@dataclass(frozen=True)
class DemoResult:
    ua_reconnects: int
    modbus_reconnects: int
    dropped_records: int


async def _observation(
    gateway: EdgeGateway,
    protocol: SourceProtocol,
    generation: int,
    name: str = "pump.p101.flow",
) -> TelemetryRecord:
    async with asyncio.timeout(10):
        while True:
            item = await gateway.next_record()
            if (
                item.source_protocol == protocol
                and item.canonical_name == name
                and item.quality == EdgeQuality.GOOD
                and item.metadata.generation >= generation
            ):
                return item


async def _unhealthy(gateway: EdgeGateway, protocol: SourceProtocol) -> None:
    async with asyncio.timeout(10):
        while gateway.health[protocol].healthy:
            await asyncio.sleep(0.01)


async def demonstrate(opcua_port: int = 4840, modbus_port: int = 1502) -> DemoResult:
    # The test driver supplies operator intent before acquisition. The gateway never
    # receives this runtime reference and can obtain telemetry only over real sockets.
    runtime = ProtocolRuntime()
    runtime.write({"request.run": True})
    simulation = IndustrialSimulation(runtime)
    for _ in range(20):
        simulation.step()
    endpoint = f"opc.tcp://127.0.0.1:{opcua_port}/blackstart/"
    ua_server: OpcUaServer | None = OpcUaServer(runtime, endpoint)
    mb_server: ModbusServer | None = ModbusServer(runtime, port=modbus_port)
    assert ua_server is not None
    await ua_server.start()
    assert mb_server is not None
    try:
        await mb_server.start()
    except BaseException:
        # A failed second listener must not leave the first listener running.
        await ua_server.stop()
        raise

    async def present(_snapshot: object) -> None:
        if ua_server is not None:
            await ua_server.publish_snapshot(runtime.snapshot())

    simulation_task = asyncio.create_task(simulation.run(pace_s=0.01, publish_snapshot=present))
    retry = Backoff(0.05, 0.2)
    try:
        async with EdgeGateway(
            opcua=OpcUaConfig(
                endpoint,
                publishing_interval_ms=20,
                sampling_interval_ms=10,
                watchdog_s=0.05,
                timeout_s=0.3,
                backoff=retry,
            ),
            modbus=ModbusConfig(
                port=modbus_port, polling_interval_s=0.05, timeout_s=0.3, backoff=retry
            ),
            buffer_capacity=128,
        ) as gateway:
            run_id = gateway.source_run_id
            ua = await _observation(gateway, SourceProtocol.OPC_UA, 1)
            mb = await _observation(gateway, SourceProtocol.MODBUS_TCP, 1)
            assert ua.metadata.source_run_id == mb.metadata.source_run_id == run_id
            assert ua.identity_version == mb.identity_version == 2
            assert isinstance(ua.value, float) and isinstance(mb.value, float)
            assert abs(ua.value - mb.value) <= 0.005
            assert ua.source_timestamp is not None and mb.source_timestamp is None
            print(f"OPC UA + Modbus normalized {ua.canonical_name}: {ua.value}/{mb.value} kg/s")
            print("Source time preserved for UA; absent for Modbus; UTC observation time on both")

            stopping = ua_server
            assert stopping is not None
            ua_server = None
            await stopping.stop()
            await _unhealthy(gateway, SourceProtocol.OPC_UA)
            await _observation(gateway, SourceProtocol.MODBUS_TCP, 1)
            assert gateway.health[SourceProtocol.MODBUS_TCP].healthy
            print("OPC UA disconnected/reconnecting; Modbus acquisition continues")
            ua_server = OpcUaServer(runtime, endpoint)
            await ua_server.start()
            resumed_ua = await _observation(gateway, SourceProtocol.OPC_UA, 2)
            assert resumed_ua.metadata.source_run_id == run_id
            assert resumed_ua.metadata.generation > ua.metadata.generation
            assert resumed_ua.event_id != ua.event_id
            print("OPC UA reconnected with a fresh session/subscription; telemetry resumed")

            assert mb_server is not None
            await mb_server.stop()
            mb_server = None
            await _unhealthy(gateway, SourceProtocol.MODBUS_TCP)
            await _observation(gateway, SourceProtocol.OPC_UA, 2, "plant.chws.temperature")
            assert gateway.health[SourceProtocol.OPC_UA].healthy
            print("Modbus disconnected/reconnecting; OPC UA acquisition continues")
            mb_server = ModbusServer(runtime, port=modbus_port)
            await mb_server.start()
            resumed_mb = await _observation(gateway, SourceProtocol.MODBUS_TCP, 2)
            assert resumed_mb.metadata.source_run_id == gateway.source_run_id == run_id
            assert resumed_mb.metadata.generation > mb.metadata.generation
            assert resumed_mb.event_id != mb.event_id
            print("Modbus reconnected; contiguous polling resumed")
            print(
                f"PASS: normalized records consumed; buffer drops={gateway.buffer.dropped_records}"
            )
            return DemoResult(
                gateway.health[SourceProtocol.OPC_UA].reconnect_count,
                gateway.health[SourceProtocol.MODBUS_TCP].reconnect_count,
                gateway.buffer.dropped_records,
            )
    finally:
        simulation_task.cancel()
        with suppress(asyncio.CancelledError):
            await simulation_task
        if ua_server is not None:
            await ua_server.stop()
        if mb_server is not None:
            await mb_server.stop()


def main() -> None:
    logging.basicConfig(level=logging.CRITICAL)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opcua-port", type=int, default=4840)
    parser.add_argument("--modbus-port", type=int, default=1502)
    args = parser.parse_args()
    asyncio.run(demonstrate(args.opcua_port, args.modbus_port))


if __name__ == "__main__":
    main()
