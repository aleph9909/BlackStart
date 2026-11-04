"""Independent source lifecycle and bounded deterministic retry policy."""

import math
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum

from packages.edge.models import SourceProtocol, positive


class ConnectionState(Enum):
    DISCONNECTED = "DISCONNECTED"
    RECONNECTING = "RECONNECTING"
    CONNECTED = "CONNECTED"


@dataclass(frozen=True)
class Backoff:
    initial_s: float = 1.0
    maximum_s: float = 5.0

    def __post_init__(self) -> None:
        positive("initial_s", self.initial_s)
        positive("maximum_s", self.maximum_s)
        if self.maximum_s < self.initial_s:
            raise ValueError("maximum_s must be at least initial_s")

    def delay(self, consecutive_failures: int) -> float:
        if consecutive_failures < 1:
            raise ValueError("failure count must be positive")
        exponent = math.log2(self.initial_s) + consecutive_failures - 1
        return self.maximum_s if exponent >= math.log2(self.maximum_s) else math.exp2(exponent)


@dataclass(frozen=True)
class SourceHealth:
    protocol: SourceProtocol
    endpoint: str
    state: ConnectionState = ConnectionState.DISCONNECTED
    last_receive: datetime | None = None
    last_error: str | None = None
    consecutive_failures: int = 0
    reconnect_count: int = 0
    generation: int = 0
    failures: int = 0

    @property
    def healthy(self) -> bool:
        return self.state == ConnectionState.CONNECTED and self.last_error is None


class HealthTracker:
    def __init__(self, protocol: SourceProtocol, endpoint: str) -> None:
        self.current = SourceHealth(protocol, endpoint)

    def attempting(self) -> None:
        self.current = replace(self.current, state=ConnectionState.RECONNECTING)

    def connected(self) -> None:
        s = self.current
        self.current = replace(
            s,
            state=ConnectionState.CONNECTED,
            last_error=None,
            generation=s.generation + 1,
            reconnect_count=s.generation,
        )

    def received(self, at: datetime) -> None:
        self.current = replace(
            self.current, last_receive=at, last_error=None, consecutive_failures=0
        )

    def failed(self, error: str, *, disconnected: bool, count_failure: bool = True) -> None:
        # A polling cycle can report a device error before a later transport loss.
        # That loss still updates connectivity/error detail without counting the cycle twice.
        increment = int(count_failure)
        self.current = replace(
            self.current,
            state=ConnectionState.DISCONNECTED if disconnected else self.current.state,
            last_error=error,
            consecutive_failures=self.current.consecutive_failures + increment,
            failures=self.current.failures + increment,
        )

    def stopped(self) -> None:
        self.current = replace(self.current, state=ConnectionState.DISCONNECTED)
