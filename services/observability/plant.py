"""Independent demo driver: existing Phase 2 scenario, real read-only acquisition elsewhere."""

import argparse
import asyncio
from dataclasses import replace

from packages.control.models import PlantControlRequest
from packages.edge.models import positive
from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import Scalar
from services.industrial_protocols.runtime import IndustrialSimulation
from services.simulator.controlled import (
    ControlChange,
    ControlledSample,
    controls_acceptance_schedule,
)


def demonstration_schedule() -> tuple[ControlChange, ...]:
    """Run the established acceptance sequence once, then restart for continuous viewing."""
    return (
        *controls_acceptance_schedule(),
        ControlChange(1230, PlantControlRequest(run=True), 400_000),
    )


def operator_values(request: PlantControlRequest) -> dict[str, Scalar]:
    """Independent scripted operator intent through the existing canonical request API."""
    return {
        "request.run": request.run,
        "request.reset": request.reset,
        "request.mode": request.mode.value,
        "control.chws.setpoint": request.setpoint_k - 273.15,
        "pump.p101.manual_request": request.manual_pump.value * 100.0,
        "chiller.ch01.manual_request": request.manual_chiller.value * 100.0,
    }


class DemonstrationPlant:
    """Service orchestration only; no Grafana, metrics or downstream command interface."""

    def __init__(self, runtime: ProtocolRuntime) -> None:
        self.runtime = runtime
        self.simulation = IndustrialSimulation(runtime)
        self.schedule = demonstration_schedule()
        self._cursor = -1

    def step(self) -> ControlledSample:
        next_cursor = self._cursor + 1
        while (
            next_cursor < len(self.schedule)
            and self.simulation.clock.now_s >= self.schedule[next_cursor].start_s
        ):
            change = self.schedule[next_cursor]
            self.runtime.write(operator_values(change.request))
            self.simulation.config = replace(
                self.simulation.config, heat_load_w=change.heat_load_w
            )
            self._cursor = next_cursor
            next_cursor += 1
        return self.simulation.step()


async def serve(
    *, host: str, opcua_port: int, modbus_port: int, pace_s: float, steps: int | None
) -> None:
    positive("wall pacing", pace_s)
    if any(not 1 <= port <= 65535 for port in (opcua_port, modbus_port)):
        raise ValueError("ports must be in 1..65535")
    if steps is not None and steps < 1:
        raise ValueError("steps must be positive")
    runtime = ProtocolRuntime()
    plant = DemonstrationPlant(runtime)
    endpoint = f"opc.tcp://{host}:{opcua_port}/blackstart/"
    async with OpcUaServer(runtime, endpoint) as ua, ModbusServer(runtime, host, modbus_port):
        print(
            "SIMULATED PLANT: scripted start/load step/MANUAL trip/reset/recovery/stop; "
            "restart at simulation 1230 s, then continuous AUTO. "
            f"1 simulated second per {pace_s:g} wall seconds; OPC UA {endpoint}",
            flush=True,
        )
        completed = 0
        while steps is None or completed < steps:
            plant.step()
            await ua.publish_snapshot(runtime.snapshot())
            completed += 1
            await asyncio.sleep(pace_s)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--opcua-port", type=int, default=4840)
    parser.add_argument("--modbus-port", type=int, default=1502)
    parser.add_argument("--pace-s", type=float, default=0.05)
    parser.add_argument("--steps", type=int)
    args = parser.parse_args()
    try:
        asyncio.run(serve(**vars(args)))
    except ValueError as error:
        parser.error(str(error))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
