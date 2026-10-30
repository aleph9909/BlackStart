"""Reproducible real-client Phase 3 acceptance: python -m services.industrial_protocols.demo."""

import argparse
import asyncio
from contextlib import suppress

from asyncua import ua
from asyncua.client.client import Client
from asyncua.common.node import Node
from asyncua.ua.uaerrors import UaStatusCodeError
from pymodbus.client import AsyncModbusTcpClient

from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import NAMESPACE_URI, OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from services.industrial_protocols.runtime import IndustrialSimulation


async def demonstrate(opcua_port: int = 4840, modbus_port: int = 1502) -> None:
    runtime = ProtocolRuntime()
    simulation = IndustrialSimulation(runtime)
    endpoint = f"opc.tcp://127.0.0.1:{opcua_port}/blackstart/"
    async with (
        OpcUaServer(runtime, endpoint),
        ModbusServer(runtime, port=modbus_port),
        Client(endpoint) as client,
    ):
        ns = await client.get_namespace_index(NAMESPACE_URI)

        def node(name: str) -> Node:
            return client.get_node(ua.NodeId(ua.String(name), ua.Int16(ns)))

        async def number(name: str) -> float:
            value: object = await node(name).read_value()
            if not isinstance(value, float):
                raise TypeError(f"{name} is not a Double")
            return value

        async def wait_until(time_s: float) -> None:
            async with asyncio.timeout(20):
                while await number("system.simulation_time") < time_s:
                    await asyncio.sleep(0.01)

        mb = AsyncModbusTcpClient("127.0.0.1", port=modbus_port)
        if not await mb.connect():
            raise RuntimeError("Modbus connection failed")
        task = asyncio.create_task(simulation.run(pace_s=0.005))
        try:
            print(f"Connected OPC UA {endpoint}, namespace {NAMESPACE_URI}; Modbus device 1")
            response = await mb.write_coil(0, True, device_id=1)
            assert not response.isError()
            await wait_until(400)
            before = await number("plant.chws.temperature")
            flow = await number("pump.p101.flow")
            response = await mb.read_input_registers(0, count=6, device_id=1)
            assert not response.isError() and response.registers[0] * 0.01 == flow
            print(
                f"AUTO settled: CHWS {before:.3f} °C; P-101 {flow:.2f} kg/s; "
                f"registers {response.registers}"
            )
            await node("control.chws.setpoint").write_value(8.0)
            target = await number("system.simulation_time") + 400
            await wait_until(target)
            after = await number("plant.chws.temperature")
            assert abs(after - 8) < 0.05 and after > before
            print(
                f"Setpoint accepted: CHWS {after:.3f} °C, "
                f"PID {await number('control.chws.output'):.3f} %"
            )
            try:
                await node("plant.chws.temperature").write_value(0.0)
            except UaStatusCodeError:
                print("Read-only CHWS network write rejected")
            else:
                raise AssertionError("read-only boundary failed")
            assert (await mb.write_register(0, 123, device_id=1)).exception_code == 2
            await node("request.mode").write_value("MANUAL")
            await node("chiller.ch01.manual_request").write_value(100.0)
            await mb.write_register(16, 0, device_id=1)
            target = await number("system.simulation_time") + 2
            await wait_until(target)
            assert await node("chiller.ch01.state").read_value() == "FAULTED"
            assert await number("chiller.ch01.command") == 0
            assert await number("chiller.ch01.actual_cooling") == 0
            assert (await mb.read_input_registers(0, count=1, device_id=1)).registers == [0]
            print(
                "Unsafe MANUAL request accepted as intent; "
                "Phase 2 latched FAULTED and held cooling at zero"
            )
            print(
                "PASS: real OPC UA/Modbus reads, setpoint response, shared scaling, "
                "read-only and hard safety"
            )
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            mb.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opcua-port", type=int, default=4840)
    parser.add_argument("--modbus-port", type=int, default=1502)
    args = parser.parse_args()
    asyncio.run(demonstrate(args.opcua_port, args.modbus_port))


if __name__ == "__main__":
    main()
