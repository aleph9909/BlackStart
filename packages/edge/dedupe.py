"""Bounded exact-replay suppression, never cross-protocol reconciliation."""

from collections import OrderedDict

from packages.edge.models import TelemetryRecord


class EventDeduplicator:
    def __init__(self, capacity: int = 4096) -> None:
        if type(capacity) is not int or capacity <= 0:
            raise ValueError("dedupe capacity must be a positive integer")
        self.capacity = capacity
        self.duplicate_records = 0
        self.evicted_keys = 0
        self._seen: OrderedDict[str, None] = OrderedDict()

    def accept(self, record: TelemetryRecord) -> bool:
        key = record.event_id
        if key in self._seen:
            self.duplicate_records += 1
            return False
        if len(self._seen) == self.capacity:
            self._seen.popitem(last=False)
            self.evicted_keys += 1
        self._seen[key] = None
        return True
