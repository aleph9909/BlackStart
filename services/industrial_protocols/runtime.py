"""Only orchestration owns plant evolution and optional wall-clock pacing."""

import asyncio
import math
from collections.abc import Awaitable, Callable, Mapping

from packages.control import PlantController, PlantControllerConfig, PlantControlState
from packages.control.pid import PIDConfig
from packages.domain import (
    FixedStepClock,
    PlantState,
    PumpCommand,
    PumpObservation,
    SimulationSample,
)
from packages.physics import ChilledWaterPlant
from packages.protocols.modbus import ModbusServer
from packages.protocols.opcua import OpcUaServer
from packages.protocols.runtime import ProtocolRuntime
from packages.protocols.tags import TagValue
from services.simulator.controlled import ControlledSample
from services.simulator.runner import SimulationConfig


class IndustrialSimulation:
    """One scan at a time, the identical Phase 2 request -> control -> physics path."""

    def __init__(self, runtime: ProtocolRuntime, config: SimulationConfig | None = None) -> None:
        self.runtime = runtime
        self.config = config or SimulationConfig()
        self.plant = ChilledWaterPlant()
        full_flow = self.plant.pump.operating_point(
            PumpCommand(1), self.plant.config.hydraulic_loop
        )
        # Any future valid manual request and the shutdown fallback must be numerically safe.
        if self.config.dt_s > self.plant.maximum_timestep_s(full_flow.water_flow_kg_s):
            raise ValueError("dt_s exceeds full-speed passive mixing limit")
        self.clock = FixedStepClock(self.config.dt_s)
        self.controller = PlantController(
            lambda command: self.plant.pump.operating_point(
                command, self.plant.config.hydraulic_loop
            ),
            PlantControllerConfig(pid=PIDConfig(sample_time_s=self.config.dt_s)),
        )
        self.physical = PlantState(
            self.config.initial_supply_temperature_k,
            self.config.initial_return_temperature_k,
        )
        self.control_state = PlantControlState()
        self.previous_flow = PumpObservation()

    def step(self) -> ControlledSample:
        # No await between request capture, control, physics and snapshot publication.
        output = self.controller.step(
            self.control_state,
            self.runtime.take_request(),
            self.physical,
            self.previous_flow,
            heat_load_w=self.config.heat_load_w,
            dt_s=self.config.dt_s,
        )
        start = self.clock.now_s
        transition = self.plant.step(self.physical, output.inputs, self.clock.step_s)
        physical = SimulationSample(start, self.clock.advance(), transition)
        self.physical = transition.next_state
        self.previous_flow = transition.observations.pump
        self.control_state = output.state
        self.runtime.publish(physical, output)
        return ControlledSample(physical, output)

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
