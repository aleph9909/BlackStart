"""Only orchestration owns plant evolution and optional wall-clock pacing."""

import asyncio
import math
from collections.abc import Awaitable, Callable, Mapping

from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import TagValue
from services.simulator.runner import SimulationConfig
from services.simulator.scan import ControlledScan


class IndustrialSimulation(ControlledScan):
    """Wall-clock pacing for the synchronous controlled scan."""

    async def run(
        self,
        *,
        pace_s: float,
        steps: int | None = None,
        publish_snapshot: Callable[[Mapping[str, TagValue]], Awaitable[None]] | None = None,
    ) -> None:
        if not math.isfinite(pace_s) or pace_s <= 0:
            raise ValueError("pace_s must be positive and finite")
        if steps is not None and steps <= 0:
            raise ValueError("steps must be positive")
        remaining = steps
        while remaining is None or remaining > 0:
            self.step()
            if publish_snapshot is not None:
                # I/O only after the synchronous control/physics/canonical publication.
                await publish_snapshot(self.runtime.snapshot())
            if remaining is not None:
                remaining -= 1
            await asyncio.sleep(pace_s)


async def run_service(
    *,
    host: str = "127.0.0.1",
    opcua_port: int = 4840,
    modbus_port: int = 1502,
    dt_s: float = 1.0,
    pace_s: float | None = None,
    steps: int | None = None,
) -> None:
    runtime = ProtocolRuntime()
    simulation = IndustrialSimulation(runtime, SimulationConfig(dt_s=dt_s))
    endpoint = f"opc.tcp://{host}:{opcua_port}/blackstart/"
    async with OpcUaServer(runtime, endpoint) as opcua, ModbusServer(runtime, host, modbus_port):
        print(
            f"OPC UA {endpoint}; Modbus {host}:{modbus_port} device 1; initially STOPPED",
            flush=True,
        )
        await simulation.run(
            pace_s=dt_s if pace_s is None else pace_s,
            steps=steps,
            publish_snapshot=opcua.publish_snapshot,
        )
