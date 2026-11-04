"""Read-only P-101 FC4/FC2 batches; no server, controller or runtime imports."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

from packages.edge.catalog import DISCRETE_POINTS, READ_ONLY_POINTS
from packages.edge.health import Backoff, HealthTracker
from packages.edge.models import (
    EdgeQuality,
    PointSpec,
    SourceClock,
    SourceMetadata,
    SourceProtocol,
    TelemetryRecord,
    positive,
    utc_now,
)
from packages.edge.normalize import decode_register, modbus_quality, record
from packages.protocols.modbus_map import DEVICE_ID, DISCRETE_INPUTS, INPUT_REGISTERS


def _check_cancelled() -> None:
    # pymodbus can consume CancelledError in a pending transaction. Reassert the
    # task's cancellation before interpreting that outcome or starting another read.
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError


@dataclass(frozen=True)
class ModbusConfig:
    host: str = "127.0.0.1"
    port: int = 1502
    device_id: int = DEVICE_ID
    polling_interval_s: float = 1.0
    timeout_s: float = 2.0
    backoff: Backoff = field(default_factory=Backoff)

    def __post_init__(self) -> None:
        positive("polling_interval_s", self.polling_interval_s)
        positive("timeout_s", self.timeout_s)
        if not 1 <= self.port <= 65535 or not 1 <= self.device_id <= 255:
            raise ValueError("invalid port/device_id")

    @property
    def endpoint(self) -> str:
        return f"tcp://{self.host}:{self.port}/device/{self.device_id}"


class ModbusSource:
    def __init__(
        self,
        config: ModbusConfig,
        emit: Callable[[TelemetryRecord], None],
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.config, self.emit, self.clock = config, emit, clock
        self.health = HealthTracker(SourceProtocol.MODBUS_TCP, config.endpoint)
        self.analog_specs = tuple(READ_ONLY_POINTS[r.tag] for r in INPUT_REGISTERS)

    def _emit(
        self,
        spec: PointSpec,
        value: float | bool | str | None,
        quality: EdgeQuality,
        at: datetime,
        address: str,
        *,
        status: int | None = None,
        error: str | None = None,
    ) -> None:
        self.emit(
            record(
                spec,
                value,
                quality,
                SourceProtocol.MODBUS_TCP,
                self.config.endpoint,
                at,
                SourceMetadata(
                    address,
                    self.health.current.generation,
                    SourceClock.NOT_PROVIDED,
                    raw_status=status,
                    error=error,
                ),
            )
        )

    async def _poll(self, client: AsyncModbusTcpClient) -> None:
        cycle_failed = False
        # Two deliberately contiguous wire operations; never a request per register.
        for code, specs in ((4, self.analog_specs), (2, DISCRETE_POINTS)):
            _check_cancelled()
            if code == 4:
                result = await client.read_input_registers(
                    INPUT_REGISTERS[0].address,
                    count=len(INPUT_REGISTERS),
                    device_id=self.config.device_id,
                )
            else:
                result = await client.read_discrete_inputs(
                    DISCRETE_INPUTS[0].address,
                    count=len(DISCRETE_INPUTS),
                    device_id=self.config.device_id,
                )
            _check_cancelled()
            at = self.clock()
            if result.isError():
                status = result.exception_code
                message = f"FC{code} device exception {status}"
                if not cycle_failed:
                    # Publish failed health before consumers can receive a failed observation.
                    # The second batch awaits network I/O; count this failed cycle only once.
                    self.health.failed(message, disconnected=False)
                cycle_failed = True
                for i, spec in enumerate(specs):
                    self._emit(
                        spec,
                        None,
                        modbus_quality(status),
                        at,
                        f"FC{code}:{i}",
                        status=status,
                        error=message,
                    )
                continue
            values = result.registers if code == 4 else result.bits
            if len(values) < len(specs):
                raise ModbusException("short P-101 response")  # type: ignore[no-untyped-call]
            for i, spec in enumerate(specs):
                try:
                    value = (
                        decode_register(values[i], INPUT_REGISTERS[i]) if code == 4 else values[i]
                    )
                    if code == 2 and type(value) is not bool:
                        raise ValueError("invalid discrete input")
                    self._emit(spec, value, EdgeQuality.GOOD, at, f"FC{code}:{i}")
                except ValueError as error:
                    message = str(error)
                    if not cycle_failed:
                        self.health.failed(message, disconnected=False)
                    cycle_failed = True
                    self._emit(spec, None, EdgeQuality.BAD, at, f"FC{code}:{i}", error=message)
        if not cycle_failed:
            self.health.received(self.clock())

    def _failure_records(self, error: str) -> None:
        at = self.clock()
        for code, specs in ((4, self.analog_specs), (2, DISCRETE_POINTS)):
            for i, spec in enumerate(specs):
                self._emit(
                    spec, None, EdgeQuality.COMMUNICATION_ERROR, at, f"FC{code}:{i}", error=error
                )

    async def run(self) -> None:
        failures = 0
        try:
            while True:
                self.health.attempting()
                client = AsyncModbusTcpClient(
                    self.config.host,
                    port=self.config.port,
                    timeout=self.config.timeout_s,
                    retries=0,
                    reconnect_delay=0,
                )
                failures_before_cycle = self.health.current.failures
                try:
                    if not await client.connect():
                        raise ConnectionError("Modbus connection failed")
                    self.health.connected()
                    while True:
                        failures_before_cycle = self.health.current.failures
                        await self._poll(client)
                        failures = 0
                        await asyncio.sleep(self.config.polling_interval_s)
                        if not client.connected:
                            raise ConnectionError("Modbus transport disconnected")
                except (OSError, TimeoutError, ModbusException) as error:
                    _check_cancelled()
                    failures += 1
                    message = f"{type(error).__name__}: {error}"
                    self.health.failed(
                        message,
                        disconnected=True,
                        count_failure=self.health.current.failures == failures_before_cycle,
                    )
                    self._failure_records(message)
                finally:
                    client.close()
                await asyncio.sleep(self.config.backoff.delay(failures))
        finally:
            self.health.stopped()
