"""Acquisition crosses real localhost protocols, including failures and fresh sessions."""

import ast
import asyncio
import socket
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from asyncua.common.subscription import Subscription

from packages.edge.catalog import READ_ONLY_POINTS
from packages.edge.gateway import EdgeGateway
from packages.edge.health import Backoff, ConnectionState
from packages.edge.modbus_source import ModbusConfig
from packages.edge.models import EdgeQuality, SourceClock, SourceProtocol
from packages.edge.opcua_source import OpcUaConfig
from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import SIMULATION_EPOCH, OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import TAGS, Access
from services.edge_gateway.demo import demonstrate
from services.industrial_protocols.runtime import IndustrialSimulation


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@asynccontextmanager
async def lab(*, publish=True, run=True, device_id=1, capacity=1024):
    runtime = ProtocolRuntime()
    simulation = IndustrialSimulation(runtime)
    # Operator/test-driver intent, never supplied by the acquisition sources.
    runtime.write({"request.run": run})
    if publish:
        for _ in range(20):
            simulation.step()
    endpoint = f"opc.tcp://127.0.0.1:{port()}/blackstart/"
    mb_port = port()
    retry = Backoff(0.02, 0.08)
    functions = []
    async with OpcUaServer(runtime, endpoint) as ua, ModbusServer(runtime, port=mb_port) as mb:

        def trace(receiving, pdu):
            if receiving:
                functions.append(pdu.function_code)
            return pdu

        mb.server.trace_pdu = trace
        async with EdgeGateway(
            opcua=OpcUaConfig(
                endpoint,
                publishing_interval_ms=20,
                sampling_interval_ms=10,
                watchdog_s=0.05,
                timeout_s=0.5,
                backoff=retry,
            ),
            modbus=ModbusConfig(
                port=mb_port,
                device_id=device_id,
                polling_interval_s=0.03,
                timeout_s=0.5,
                backoff=retry,
            ),
            buffer_capacity=capacity,
        ) as gateway:
            yield SimpleNamespace(
                runtime=runtime,
                simulation=simulation,
                ua=ua,
                mb=mb,
                gateway=gateway,
                functions=functions,
            )


async def until(gateway, predicate):
    async with asyncio.timeout(10):
        while True:
            item = await gateway.next_record()
            if predicate(item):
                return item


def test_live_normalized_dual_protocol_metadata_and_readonly_boundary():
    async def check():
        started = datetime.now(UTC)
        async with lab() as fixture:
            pending = {
                n: fixture.runtime.snapshot()[n]
                for n, d in TAGS.items()
                if d.access == Access.READ_WRITE
            }
            expected = {(SourceProtocol.OPC_UA, n) for n in READ_ONLY_POINTS}
            expected |= {
                (SourceProtocol.MODBUS_TCP, n)
                for n in (
                    "pump.p101.flow",
                    "pump.p101.head",
                    "pump.p101.differential_pressure",
                    "pump.p101.command",
                    "pump.p101.state",
                    "pump.p101.owner",
                    "pump.p101.running",
                    "pump.p101.starting",
                    "pump.p101.stopping",
                )
            }
            observed = {}
            async with asyncio.timeout(10):
                while expected - observed.keys():
                    item = await fixture.gateway.next_record()
                    observed[item.source_protocol, item.canonical_name] = item
            assert len(READ_ONLY_POINTS) == 35
            assert all(
                item.metadata.source_run_id == fixture.gateway.source_run_id
                and item.identity_version == 2
                for item in observed.values()
            )
            assert all(item.quality == EdgeQuality.GOOD for item in observed.values())
            for name in (
                "pump.p101.flow",
                "pump.p101.head",
                "pump.p101.differential_pressure",
                "pump.p101.command",
                "pump.p101.state",
                "pump.p101.owner",
            ):
                ua = observed[SourceProtocol.OPC_UA, name]
                mb = observed[SourceProtocol.MODBUS_TCP, name]
                assert ua.data_type == mb.data_type and ua.engineering_unit == mb.engineering_unit
                if isinstance(ua.value, float):
                    assert mb.value == pytest.approx(ua.value, abs=0.005)
                else:
                    assert mb.value == ua.value
                assert ua.source_timestamp == SIMULATION_EPOCH + timedelta(seconds=19)
                assert ua.metadata.raw_status == 0 and ua.metadata.server_timestamp is not None
                assert ua.metadata.clock == SourceClock.SIMULATION_EPOCH
                assert mb.source_timestamp is None and mb.metadata.server_timestamp is None
                assert mb.metadata.clock == SourceClock.NOT_PROVIDED
                assert started <= ua.observed_timestamp <= datetime.now(UTC)
                assert started <= mb.observed_timestamp <= datetime.now(UTC)
                assert ua.event_id != mb.event_id
            assert observed[SourceProtocol.MODBUS_TCP, "pump.p101.running"].value is True
            assert observed[SourceProtocol.MODBUS_TCP, "pump.p101.starting"].value is False
            assert observed[SourceProtocol.MODBUS_TCP, "pump.p101.stopping"].value is False
            assert observed[SourceProtocol.OPC_UA, "plant.chws.temperature"].source_timestamp == (
                SIMULATION_EPOCH + timedelta(seconds=20)
            )
            before = fixture.runtime.snapshot()["plant.chws.temperature"]
            fixture.simulation.step()
            await fixture.ua.publish_snapshot(fixture.runtime.snapshot())
            changed = await until(
                fixture.gateway,
                lambda r: (
                    r.source_protocol == SourceProtocol.OPC_UA
                    and r.canonical_name == "plant.chws.temperature"
                    and r.source_timestamp == SIMULATION_EPOCH + timedelta(seconds=21)
                ),
            )
            assert changed.value != before.value
            assert fixture.functions and set(fixture.functions) == {2, 4}
            assert pending == {n: fixture.runtime.snapshot()[n] for n in pending}
            assert all(h.healthy for h in fixture.gateway.health.values())
        assert all(h.state == ConnectionState.DISCONNECTED for h in fixture.gateway.health.values())

    asyncio.run(check())


def test_unavailable_real_reads_are_not_zero_and_quality_recovers():
    async def check():
        async with lab(publish=False) as fixture:
            ua = await until(
                fixture.gateway,
                lambda r: (
                    r.source_protocol == SourceProtocol.OPC_UA
                    and r.canonical_name == "pump.p101.flow"
                ),
            )
            mb = await until(
                fixture.gateway,
                lambda r: (
                    r.source_protocol == SourceProtocol.MODBUS_TCP
                    and r.canonical_name == "pump.p101.flow"
                ),
            )
            assert ua.quality == mb.quality == EdgeQuality.UNAVAILABLE
            assert ua.value is mb.value is None
            assert ua.metadata.source_run_id == mb.metadata.source_run_id
            assert ua.metadata.source_run_id == fixture.gateway.source_run_id
            assert mb.metadata.raw_status == 4
            assert ua.metadata.raw_status is not None
            fixture.simulation.step()
            await fixture.ua.publish_snapshot(fixture.runtime.snapshot())
            for protocol in SourceProtocol:
                resumed = await until(
                    fixture.gateway,
                    lambda r, protocol=protocol: (
                        r.source_protocol == protocol
                        and r.canonical_name == "pump.p101.flow"
                        and r.quality == EdgeQuality.GOOD
                    ),
                )
                assert resumed.value == 16

    asyncio.run(check())


def test_real_modbus_device_exception_keeps_opcua_acquisition_alive():
    async def check():
        async with lab(device_id=2) as fixture:
            failed = await until(
                fixture.gateway, lambda r: r.source_protocol == SourceProtocol.MODBUS_TCP
            )
            assert failed.quality == EdgeQuality.DEVICE_ERROR
            assert failed.value is None and failed.metadata.raw_status == 11
            assert failed.metadata.source_run_id == fixture.gateway.source_run_id
            fixture.simulation.step()
            await fixture.ua.publish_snapshot(fixture.runtime.snapshot())
            ua = await until(fixture.gateway, lambda r: r.source_protocol == SourceProtocol.OPC_UA)
            assert ua.quality == EdgeQuality.GOOD
            assert not fixture.gateway.health[SourceProtocol.MODBUS_TCP].healthy
            assert fixture.gateway.health[SourceProtocol.MODBUS_TCP].last_error is not None

    asyncio.run(check())


def test_real_disconnects_reconnects_resubscriptions_and_independent_sources():
    async def check():
        result = await demonstrate(port(), port())
        assert result.ua_reconnects >= 1 and result.modbus_reconnects >= 1

    asyncio.run(check())


def test_slow_consumer_is_bounded_and_shutdown_drains_memory():
    async def check():
        async with lab(capacity=3) as fixture:
            async with asyncio.timeout(10):
                while not all(h.healthy for h in fixture.gateway.health.values()):
                    await asyncio.sleep(0.01)
                while fixture.gateway.buffer.dropped_records < 5:
                    await asyncio.sleep(0.01)
            assert len(fixture.gateway.buffer) <= 3
        records = [r async for r in fixture.gateway.records()]
        assert 0 < len(records) <= 3
        assert all(r.metadata.source_run_id == fixture.gateway.source_run_id for r in records)
        assert [r.sequence for r in records] == sorted(r.sequence for r in records)

    asyncio.run(check())


def test_source_layer_has_no_actuation_calls_or_live_plant_imports():
    root = Path(__file__).resolve().parents[2] / "packages" / "edge"
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text())
        for item in ast.walk(tree):
            if isinstance(item, ast.ImportFrom):
                module = item.module or ""
                assert not module.startswith(("packages.physics", "packages.control", "services"))
                assert module not in {
                    "packages.protocols.runtime",
                    "packages.protocols.opcua",
                    "packages.protocols.modbus",
                }
            if isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute):
                assert not item.func.attr.startswith(("write_", "set_value"))


def test_cancellation_during_real_modbus_transaction_closes_gateway():
    async def check():
        async with lab() as fixture:
            async with asyncio.timeout(10):
                while not all(h.healthy for h in fixture.gateway.health.values()):
                    await asyncio.sleep(0.01)
            entered = asyncio.Event()
            release = asyncio.Event()
            original = fixture.mb.server.context.async_getValues

            async def delayed_read(*args):
                entered.set()
                await release.wait()
                return await original(*args)

            # Delay a real server response, then stop while the real client is awaiting it.
            fixture.mb.server.context.async_getValues = delayed_read
            try:
                async with asyncio.timeout(5):
                    await entered.wait()
                async with asyncio.timeout(2):
                    await fixture.gateway.stop()
            finally:
                release.set()
            assert all(
                h.state == ConnectionState.DISCONNECTED for h in fixture.gateway.health.values()
            )

    asyncio.run(check())


def test_stopped_plant_zero_command_remains_good_double_over_both_protocols():
    async def check():
        async with lab(run=False) as fixture:
            for protocol in SourceProtocol:
                command = await until(
                    fixture.gateway,
                    lambda r, protocol=protocol: (
                        r.source_protocol == protocol and r.canonical_name == "pump.p101.command"
                    ),
                )
                assert command.quality == EdgeQuality.GOOD
                assert type(command.value) is float and command.value == 0.0
            assert all(h.healthy for h in fixture.gateway.health.values())
            assert fixture.runtime.snapshot()["request.run"].value is False

    asyncio.run(check())


def test_asyncua_wrapped_subscription_timeout_reconnects(monkeypatch):
    original = Subscription.create_monitored_items
    attempts = 0

    async def timeout_once(self, requests):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            try:
                raise TimeoutError("simulated client request timeout")
            except TimeoutError as error:
                raise Exception(
                    "Unhandled exception while sending request to OPC UA server"
                ) from error
        return await original(self, requests)

    monkeypatch.setattr(Subscription, "create_monitored_items", timeout_once)

    async def check():
        async with lab() as fixture:
            source = SourceProtocol.OPC_UA
            lost = await until(
                fixture.gateway,
                lambda row: (
                    row.source_protocol == source and row.quality == EdgeQuality.COMMUNICATION_ERROR
                ),
            )
            restored = await until(
                fixture.gateway,
                lambda row: (
                    row.source_protocol == source
                    and row.quality == EdgeQuality.GOOD
                    and row.canonical_name == lost.canonical_name
                ),
            )
            assert attempts == 2
            assert lost.value is None and lost.source_timestamp is None
            assert restored.metadata.generation > lost.metadata.generation
            assert fixture.gateway.health[source].healthy

    asyncio.run(check())
