"""Independent acquisition tasks feeding a single normalized consumer boundary."""

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import datetime
from types import MappingProxyType
from uuid import uuid4

from packages.edge.buffer import BufferClosed, EdgeBuffer
from packages.edge.dedupe import EventDeduplicator
from packages.edge.health import SourceHealth
from packages.edge.modbus_source import ModbusConfig, ModbusSource
from packages.edge.models import SourceProtocol, TelemetryRecord, utc_now
from packages.edge.opcua_source import OpcUaConfig, OpcUaSource


class EdgeGateway:
    """One lifecycle per instance, memory only, no command or protocol write interface."""

    def __init__(
        self,
        *,
        opcua: OpcUaConfig | None = None,
        modbus: ModbusConfig | None = None,
        buffer_capacity: int = 1024,
        dedupe_capacity: int = 4096,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.buffer = EdgeBuffer(buffer_capacity)
        self.dedupe = EventDeduplicator(dedupe_capacity)
        # One acquisition lifecycle per instance, shared by both protocols and all reconnects.
        self._source_run_id = str(uuid4())
        self.opcua = OpcUaSource(opcua or OpcUaConfig(), self._emit, clock)
        self.modbus = ModbusSource(modbus or ModbusConfig(), self._emit, clock)
        self._runner: asyncio.Task[None] | None = None
        self._sequence = 0

    @property
    def source_run_id(self) -> str:
        return self._source_run_id

    @property
    def health(self) -> Mapping[SourceProtocol, SourceHealth]:
        return MappingProxyType(
            {
                SourceProtocol.OPC_UA: self.opcua.health.current,
                SourceProtocol.MODBUS_TCP: self.modbus.health.current,
            }
        )

    def _emit(self, record: TelemetryRecord) -> None:
        record = replace(
            record, metadata=replace(record.metadata, source_run_id=self.source_run_id)
        )
        if self.dedupe.accept(record):
            self._sequence += 1
            self.buffer.put(replace(record, sequence=self._sequence))

    async def _run(self) -> None:
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(self.opcua.run())
                tasks.create_task(self.modbus.run())
        finally:
            self.buffer.close()

    async def start(self) -> None:
        if self._runner is not None:
            raise RuntimeError("gateway instance has already been started")
        self._runner = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._runner is not None:
            self._runner.cancel()
            with suppress(asyncio.CancelledError):
                await self._runner
        self.buffer.close()

    async def next_record(self) -> TelemetryRecord:
        try:
            return await self.buffer.get()
        except BufferClosed:
            if self._runner is not None and self._runner.done() and not self._runner.cancelled():
                error = self._runner.exception()
                if error is not None:
                    raise RuntimeError("gateway acquisition failed") from error
            raise

    async def records(self) -> AsyncIterator[TelemetryRecord]:
        while True:
            try:
                yield await self.next_record()
            except BufferClosed:
                return

    async def __aenter__(self) -> "EdgeGateway":
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.stop()
