"""Single-event-loop FIFO: bounded drop-oldest memory, explicit drain-before-close."""

import asyncio
from collections import deque

from packages.edge.models import TelemetryRecord


class BufferClosed(Exception):
    pass


class EdgeBuffer:
    def __init__(self, capacity: int = 1024) -> None:
        if type(capacity) is not int or capacity <= 0:
            raise ValueError("capacity must be a positive integer")
        self.capacity = capacity
        self.dropped_records = 0
        self._items: deque[TelemetryRecord] = deque()
        self._ready = asyncio.Event()
        self._closed = False

    def __len__(self) -> int:
        return len(self._items)

    def put(self, record: TelemetryRecord) -> None:
        if self._closed:
            raise BufferClosed("buffer is closed")
        if len(self._items) == self.capacity:
            self._items.popleft()
            self.dropped_records += 1
        self._items.append(record)
        self._ready.set()

    async def get(self) -> TelemetryRecord:
        while not self._items:
            if self._closed:
                raise BufferClosed("buffer drained")
            self._ready.clear()
            await self._ready.wait()
        return self._items.popleft()

    def close(self) -> None:
        self._closed = True
        self._ready.set()
