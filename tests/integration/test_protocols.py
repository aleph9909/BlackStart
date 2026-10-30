"""Actual localhost OPC UA and Modbus clients; no transport mocks."""

import asyncio
import socket
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from asyncua import Client, ua
from pymodbus.client import AsyncModbusTcpClient

from packages.protocols.modbus import (
    INPUT_REGISTERS,
    ModbusServer,
)
from packages.protocols.opcua import NAMESPACE_URI, SIMULATION_EPOCH, OpcUaServer, object_path
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import TAGS, Access, DataType, Quality
from services.industrial_protocols.runtime import IndustrialSimulation


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@asynccontextmanager
async def connected(*, publish=True):
    runtime = ProtocolRuntime()
    simulation = IndustrialSimulation(runtime)
    if publish:
        simulation.step()
    ua_port, mb_port = port(), port()
    endpoint = f"opc.tcp://127.0.0.1:{ua_port}/blackstart/"
    async with (
        OpcUaServer(runtime, endpoint) as server,
        ModbusServer(runtime, port=mb_port),
        Client(endpoint) as client,
    ):
        mb = AsyncModbusTcpClient("127.0.0.1", port=mb_port)
        assert await mb.connect()
        try:
            ns = await client.get_namespace_index(NAMESPACE_URI)
            yield runtime, simulation, server, client, mb, ns
        finally:
            mb.close()
    # Listening sockets must have closed on normal context exit.
    for closed_port in (ua_port, mb_port):
        with socket.socket() as sock:
            assert sock.connect_ex(("127.0.0.1", closed_port)) != 0


def node(client, ns, name):
    return client.get_node(ua.NodeId(name, ns))


async def write(client, ns, name, value):
    await node(client, ns, name).write_value(value)


def test_opcua_hierarchy_types_units_values_and_timestamps():
    async def check():
        async with connected() as (runtime, _sim, server, client, _mb, ns):
            assert ns == server.namespace
            root = await client.nodes.objects.get_child([f"{ns}:BlackStart"])
            assert {
                q.Name
                for q in [await child.read_browse_name() for child in await root.get_children()]
            } == {
                "Plant",
                "Equipment",
                "Controls",
                "Safety",
                "System",
            }
            snapshot = runtime.snapshot()
            variants = {
                DataType.DOUBLE: ua.VariantType.Double,
                DataType.BOOLEAN: ua.VariantType.Boolean,
                DataType.STRING: ua.VariantType.String,
            }
            for name, definition in TAGS.items():
                path = [
                    f"{ns}:BlackStart",
                    *(f"{ns}:{p}" for p in object_path(name)),
                    f"{ns}:{name}",
                ]
                browsed = await client.nodes.objects.get_child(path)
                assert browsed.nodeid == ua.NodeId(name, ns)
                assert (
                    await browsed.read_data_type_as_variant_type() == variants[definition.data_type]
                )
                dv = await browsed.read_data_value(raise_on_bad_status=False)
                expected = snapshot[name]
                assert dv.Value.Value == expected.value
                assert dv.StatusCode.is_good() == (expected.quality == Quality.GOOD)
                assert dv.SourceTimestamp == SIMULATION_EPOCH + timedelta(
                    seconds=expected.simulation_time_s
                )
                assert dv.ServerTimestamp.year >= 2026
                if definition.data_type == DataType.DOUBLE:
                    units = await browsed.get_child("0:EngineeringUnits")
                    assert (await units.read_value()).DisplayName.Text == definition.unit
            # Distinguish start PV from end mixed temperature and their source timestamps.
            assert snapshot["control.chws.process_variable"].simulation_time_s == 0
            assert snapshot["plant.chws.temperature"].simulation_time_s == 1

    asyncio.run(check())


def test_opcua_node_ids_are_stable_across_startups():
    async def check():
        ids = []
        for _ in range(2):
            async with connected() as (_, _, server, _, _, _ns):
                ids.append(
                    {
                        n: (v.nodeid.Identifier, v.nodeid.NamespaceIndex)
                        for n, v in server.nodes.items()
                    }
                )
        assert ids[0] == ids[1]

    asyncio.run(check())


def test_unavailable_is_bad_not_fabricated_zero():
    async def check():
        async with connected(publish=False) as (_runtime, sim, _server, client, mb, ns):
            dv = await node(client, ns, "pump.p101.flow").read_data_value(raise_on_bad_status=False)
            assert dv.StatusCode.is_bad() and dv.Value.Value is None
            assert (await mb.read_input_registers(0, count=1, device_id=1)).exception_code == 4
            sim.step()
            dv = await node(client, ns, "chiller.ch01.leaving_temperature").read_data_value(
                raise_on_bad_status=False
            )
            assert dv.StatusCode.is_bad() and dv.Value.Value is None
            assert await node(client, ns, "pump.p101.flow").read_value() == 0

    asyncio.run(check())


def test_opcua_every_readonly_tag_rejects_writes():
    async def check():
        async with connected() as (runtime, _sim, _server, client, _mb, ns):
            before = runtime.snapshot()
            for name, definition in TAGS.items():
                if definition.access == Access.READ_ONLY:
                    value = {
                        DataType.DOUBLE: 20.0,
                        DataType.BOOLEAN: True,
                        DataType.STRING: "RUNNING",
                    }[definition.data_type]
                    with pytest.raises(ua.UaStatusCodeError) as error:
                        await write(client, ns, name, value)
                    assert error.value.code == ua.StatusCodes.BadUserAccessDenied
            assert runtime.snapshot() == before
            # A client cannot change AccessLevel to turn telemetry writable.
            with pytest.raises(ua.UaStatusCodeError):
                await node(client, ns, "plant.chws.temperature").set_writable()

    asyncio.run(check())


@pytest.mark.parametrize(
    "name,bad,status",
    [
        ("control.chws.setpoint", 30.0, ua.StatusCodes.BadOutOfRange),
        ("control.chws.setpoint", float("nan"), ua.StatusCodes.BadOutOfRange),
        ("control.chws.setpoint", 7, ua.StatusCodes.BadTypeMismatch),
        ("control.chws.setpoint", [7.0], ua.StatusCodes.BadTypeMismatch),
        ("pump.p101.manual_request", -0.1, ua.StatusCodes.BadOutOfRange),
        ("chiller.ch01.manual_request", 100.01, ua.StatusCodes.BadOutOfRange),
        ("request.mode", "BYPASS", ua.StatusCodes.BadOutOfRange),
        ("request.run", 1, ua.StatusCodes.BadTypeMismatch),
    ],
)
def test_opcua_invalid_requests_rejected_without_mutation(name, bad, status):
    async def check():
        async with connected() as (runtime, _sim, _server, client, _mb, ns):
            before = runtime.snapshot()
            with pytest.raises(ua.UaStatusCodeError) as error:
                await write(client, ns, name, bad)
            assert error.value.code == status
            assert runtime.snapshot() == before

    asyncio.run(check())


def test_setpoint_write_is_a_request_then_pid_and_temperatures_respond():
    async def check():
        async with connected() as (runtime, sim, _server, client, _mb, ns):
            await write(client, ns, "request.run", True)
            for _ in range(400):
                sim.step()
            before = runtime.snapshot()
            await write(client, ns, "control.chws.setpoint", 8.0)
            assert await node(client, ns, "control.chws.applied_setpoint").read_value() == 7.0
            first = sim.step()
            assert first.control.request.setpoint_k == 281.15
            assert first.control.pid.output < before["control.chws.output"].value / 100
            for _ in range(400):
                sim.step()
            after = runtime.snapshot()
            assert after["plant.chws.temperature"].value == pytest.approx(8, abs=0.05)
            assert after["plant.chws.temperature"].value > before["plant.chws.temperature"].value
            assert after["control.chws.applied_setpoint"].value == 8

    asyncio.run(check())


def test_modbus_map_scaling_status_identity_and_cross_protocol_truth():
    async def check():
        async with connected() as (runtime, sim, _server, client, mb, ns):
            await write(client, ns, "request.run", True)
            for _ in range(20):
                sim.step()
            snapshot = runtime.snapshot()
            registers = await mb.read_input_registers(0, count=6, device_id=1)
            assert not registers.isError()
            for reg, raw in zip(INPUT_REGISTERS, registers.registers, strict=True):
                engineering = await node(client, ns, reg.tag).read_value()
                assert engineering == snapshot[reg.tag].value
                if reg.codes:
                    assert raw == reg.codes[engineering]
                else:
                    assert raw * reg.scale == pytest.approx(engineering, abs=reg.scale / 2)
            assert registers.registers[:4] == [1600, 1280, 12557, 8000]
            bits = await mb.read_discrete_inputs(0, count=3, device_id=1)
            assert bits.bits[:3] == [True, False, False]
            identity = await mb.read_device_information(device_id=1)
            assert b"P101" in identity.information.values()

    asyncio.run(check())


def test_modbus_manual_register_range_access_address_and_unsupported_functions():
    async def check():
        async with connected() as (_runtime, sim, _server, client, mb, ns):
            await write(client, ns, "request.mode", "MANUAL")
            assert not (await mb.write_register(16, 6500, device_id=1)).isError()
            assert (await mb.read_holding_registers(16, count=1, device_id=1)).registers == [6500]
            assert await node(client, ns, "pump.p101.manual_request").read_value() == 65.0
            await write(client, ns, "request.run", True)
            sample = sim.step()
            assert sample.control.request.manual_pump.value == 0.65
            assert sample.control.inputs.pump_command.value == 0.65
            for address in range(6):
                # FC6 targets holding memory, never the similarly numbered FC4 measurement.
                assert (await mb.write_register(address, 123, device_id=1)).exception_code == 2
            for address in (6, 40017):
                assert (
                    await mb.read_input_registers(address, count=1, device_id=1)
                ).exception_code == 2
            assert (await mb.write_register(16, 10001, device_id=1)).exception_code == 3
            assert (await mb.write_registers(16, [5000, 1], device_id=1)).exception_code == 2
            assert (await mb.read_holding_registers(16, count=1, device_id=1)).registers == [6500]
            assert (await mb.read_discrete_inputs(3, count=1, device_id=1)).exception_code == 2
            assert (await mb.write_coil(0, True, device_id=1)).exception_code == 1
            assert (
                await mb.mask_write_register(address=16, and_mask=0, or_mask=100, device_id=1)
            ).exception_code == 1
            assert (await mb.read_input_registers(0, count=1, device_id=2)).exception_code == 11

    asyncio.run(check())


def test_network_manual_requests_cannot_bypass_permissives_trip_latch_or_shutdown():
    async def check():
        async with connected() as (runtime, sim, _server, client, mb, ns):
            await write(client, ns, "request.mode", "MANUAL")
            await write(client, ns, "chiller.ch01.manual_request", 100.0)
            await mb.write_register(16, 1000, device_id=1)  # 10%, below 5 kg/s
            await write(client, ns, "request.run", True)
            for _ in range(20):
                sample = sim.step()
                assert sample.control.inputs.chiller_command.value == 0
                assert sample.physical.transition.observations.chiller.cooling_power_w == 0
            await mb.write_register(16, 8000, device_id=1)
            for _ in range(20):
                sample = sim.step()
            assert sample.control.inputs.chiller_command.value == 1
            await mb.write_register(16, 0, device_id=1)
            tripped = sim.step()
            assert tripped.control.interlocks.loss_of_flow
            assert tripped.control.state.chiller.state.value == "FAULTED"
            assert tripped.control.inputs.chiller_command.value == 0
            assert tripped.physical.transition.observations.chiller.cooling_power_w == 0
            assert await node(client, ns, "alarm.chiller_tripped").read_value() is True
            await mb.write_register(16, 8000, device_id=1)
            await write(client, ns, "request.reset", True)  # RUN still prevents reset
            assert sim.step().control.state.chiller.state.value == "FAULTED"
            assert await node(client, ns, "request.reset").read_value() is False
            await write(client, ns, "request.run", False)
            await write(client, ns, "request.reset", True)
            assert sim.step().control.state.chiller.state.value == "OFF"
            for _ in range(12):
                sim.step()
            await write(client, ns, "request.run", True)
            for _ in range(20):
                sim.step()
            assert runtime.snapshot()["chiller.ch01.command"].value == 100
            # Atomic STOP then zero speed request, consumed together next scan.
            await write(client, ns, "request.run", False)
            await mb.write_register(16, 0, device_id=1)
            stop = sim.step()
            assert stop.control.pump_owner == "SEQUENCE"
            assert stop.control.inputs.pump_command.value == 0.8
            assert not stop.control.interlocks.tripped

    asyncio.run(check())


def test_opcua_pump_write_trips_in_same_scan_and_auto_keeps_ownership():
    async def check():
        async with connected() as (_runtime, sim, _server, client, _mb, ns):
            await write(client, ns, "request.run", True)
            await write(client, ns, "pump.p101.manual_request", 0.0)
            for _ in range(20):
                sample = sim.step()
            assert (
                sample.control.inputs.pump_command.value == 0.8
            )  # AUTO ignores stored manual request
            await write(client, ns, "request.mode", "MANUAL")
            sample = sim.step()
            assert sample.control.interlocks.loss_of_flow
            assert sample.control.inputs.chiller_command.value == 0

    asyncio.run(check())


def test_modbus_wire_byte_order_and_absent_coil_area():
    async def request(port_number, pdu):
        import struct

        reader, writer = await asyncio.open_connection("127.0.0.1", port_number)
        try:
            writer.write(struct.pack(">HHHB", 77, 0, len(pdu) + 1, 1) + pdu)
            await writer.drain()
            header = await reader.readexactly(7)
            tid, protocol, length, device = struct.unpack(">HHHB", header)
            assert (tid, protocol, device) == (77, 0, 1)
            return await reader.readexactly(length - 1)
        finally:
            writer.close()
            await writer.wait_closed()

    async def check():
        runtime = ProtocolRuntime()
        sim = IndustrialSimulation(runtime)
        runtime.write({"request.run": True})
        for _ in range(20):
            sim.step()
        mb_port = port()
        async with ModbusServer(runtime, port=mb_port):
            # FC4 input 30001 / wire address 0: raw flow=1600=0x0640, high byte first.
            assert await request(mb_port, b"\x04\x00\x00\x00\x01") == b"\x04\x02\x06\x40"
            before = runtime.snapshot()
            assert await request(mb_port, b"\x05\x00\x00\x12\x34") == b"\x85\x01"
            assert runtime.snapshot() == before
            # Entire coil area is unsupported, including removed plant RUN/reset addresses.
            assert await request(mb_port, b"\x0f\x00\x01\x00\x02\x01\x03") == b"\x8f\x01"
            assert runtime.snapshot() == before

    asyncio.run(check())


def test_live_network_writes_during_scans_are_coherent_and_service_cancels_cleanly():
    from contextlib import suppress

    async def check():
        async with connected() as (runtime, sim, _server, client, mb, ns):
            task = asyncio.create_task(
                sim.run(pace_s=0.001, publish_snapshot=_server.publish_snapshot)
            )
            try:
                await write(client, ns, "request.run", True)
                for value in (45.0, 55.0, 65.0, 75.0):
                    await asyncio.gather(
                        write(client, ns, "control.chws.setpoint", 8.0),
                        mb.write_register(16, round(value * 100), device_id=1),
                    )
                    assert runtime.snapshot()["pump.p101.manual_request"].value == pytest.approx(
                        value
                    )
                    # One UA multi-read observes a single completed control/physical interval.
                    values = await client.read_values(
                        [
                            node(client, ns, "pump.p101.command"),
                            node(client, ns, "pump.p101.flow"),
                        ]
                    )
                    assert values[1] == pytest.approx(values[0] * 0.2)
                assert runtime.snapshot()["control.chws.setpoint"].value == 8
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    asyncio.run(check())


def test_opcua_identity_separates_application_from_information_namespace():
    async def check():
        async with connected() as (_runtime, _sim, _server, client, _mb, ns):
            endpoints = await client.get_endpoints()
            for endpoint in endpoints:
                assert endpoint.Server.ApplicationUri == "urn:blackstart:server"
                assert endpoint.Server.ProductUri == "urn:blackstart"
                assert endpoint.Server.ApplicationType == ua.ApplicationType.Server
                assert endpoint.SecurityMode == ua.MessageSecurityMode.None_
                assert [p.TokenType for p in endpoint.UserIdentityTokens] == [
                    ua.UserTokenType.Anonymous
                ]
            assert (await client.get_namespace_array())[ns] == NAMESPACE_URI

    asyncio.run(check())


def test_p101_has_no_coils_or_supervisory_write_authority():
    async def check():
        async with connected() as (runtime, _sim, _server, _client, mb, _ns):
            before = runtime.snapshot()
            for address in (0, 1, 2, 16):
                assert (await mb.read_coils(address, count=1, device_id=1)).exception_code == 1
                assert (await mb.write_coil(address, True, device_id=1)).exception_code == 1
                assert (
                    await mb.write_coils(address, [True, True], device_id=1)
                ).exception_code == 1
            assert runtime.snapshot() == before
            assert (await mb.read_discrete_inputs(3, count=1, device_id=1)).exception_code == 2
            assert (
                await mb.readwrite_registers(
                    read_address=16,
                    read_count=1,
                    write_address=16,
                    values=[5000],
                    device_id=1,
                )
            ).exception_code == 1
            assert runtime.snapshot() == before

    asyncio.run(check())


def test_real_opcua_subscription_receives_canonical_scan_values_quality_and_source_time():
    class Handler:
        def __init__(self):
            self.queue = asyncio.Queue()

        def datachange_notification(self, changed_node, _value, data):
            self.queue.put_nowait((changed_node.nodeid.Identifier, data.monitored_item.Value))

    async def check():
        async with connected(publish=False) as (runtime, sim, server, client, mb, ns):
            names = (
                "plant.chws.temperature",
                "pump.p101.flow",
                "chiller.ch01.leaving_temperature",
                "pump.p101.manual_request",
            )
            handler = Handler()
            subscription = await client.create_subscription(10, handler)
            handles = await subscription.subscribe_data_change(
                [node(client, ns, name) for name in names],
                queuesize=20,
                sampling_interval=1,
            )
            expected = {}

            async def present(snapshot):
                for name in names:
                    tag = snapshot[name]
                    expected[name, tag.simulation_time_s, tag.quality] = tag.value
                await server.publish_snapshot(snapshot)

            try:
                # Real initial monitored-item notifications preserve missing model values.
                async with asyncio.timeout(5):
                    initial = [await handler.queue.get() for _ in names]
                assert {name for name, _ in initial} == set(names)
                for name, dv in initial:
                    tag = runtime.snapshot()[name]
                    assert dv.StatusCode.is_good() == (tag.quality == Quality.GOOD)
                    assert dv.Value.Value == tag.value
                    assert dv.SourceTimestamp == SIMULATION_EPOCH

                await write(client, ns, "request.mode", "MANUAL")
                await write(client, ns, "request.run", True)
                await sim.run(pace_s=0.02, steps=4, publish_snapshot=present)
                assert not (await mb.write_register(16, 6500, device_id=1)).isError()
                await sim.run(pace_s=0.02, steps=4, publish_snapshot=present)

                received = []
                # Waiting for the final CHWS notification proves updates, not just initial values.
                async with asyncio.timeout(5):
                    while True:
                        name, dv = await handler.queue.get()
                        received.append((name, dv))
                        if name == "plant.chws.temperature" and dv.SourceTimestamp == (
                            SIMULATION_EPOCH + timedelta(seconds=8)
                        ):
                            break
                # Include any later callbacks from the same publication batch.
                while not handler.queue.empty():
                    received.append(handler.queue.get_nowait())
                for name, dv in received:
                    time_s = (dv.SourceTimestamp - SIMULATION_EPOCH).total_seconds()
                    assert dv.StatusCode.is_good()
                    assert dv.Value.Value == expected[name, time_s, Quality.GOOD]
                    assert dv.ServerTimestamp.year >= 2026
                temperatures = [dv for name, dv in received if name == names[0]]
                assert len(temperatures) >= 3
                assert len({dv.Value.Value for dv in temperatures}) >= 3
                assert [dv.SourceTimestamp for dv in temperatures] == sorted(
                    dv.SourceTimestamp for dv in temperatures
                )
                flow = [
                    (dv.Value.Value, dv.SourceTimestamp)
                    for name, dv in received
                    if name == names[1]
                ]
                assert (16.0, SIMULATION_EPOCH) in flow
                assert any(
                    value == pytest.approx(13.0)
                    and stamp == SIMULATION_EPOCH + timedelta(seconds=4)
                    for value, stamp in flow
                )
                requests = [dv for name, dv in received if name == "pump.p101.manual_request"]
                assert any(
                    dv.Value.Value == 65.0
                    and dv.SourceTimestamp == (SIMULATION_EPOCH + timedelta(seconds=4))
                    for dv in requests
                )
                # Both read and subscription paths present the same canonical end/start times.
                for name in names:
                    dv = await node(client, ns, name).read_data_value()
                    tag = runtime.snapshot()[name]
                    assert dv.Value.Value == tag.value
                    assert dv.SourceTimestamp == SIMULATION_EPOCH + timedelta(
                        seconds=tag.simulation_time_s
                    )
            finally:
                await subscription.unsubscribe(handles)
                await subscription.delete()

    asyncio.run(check())
