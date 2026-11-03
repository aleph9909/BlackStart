"""Sink connectivity and durability progress, without a metrics framework."""

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum

from packages.edge.models import utc_now


class SinkState(Enum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    RECONNECTING = "RECONNECTING"


@dataclass(frozen=True)
class SinkHealth:
    state: SinkState = SinkState.DISCONNECTED
    last_success: datetime | None = None
    last_error: str | None = None
    failures: int = 0
    consecutive_failures: int = 0
    connections: int = 0


class HealthTracker:
    def __init__(self) -> None:
        self.current = SinkHealth()

    def attempting(self) -> None:
        self.current = replace(
            self.current,
            state=SinkState.CONNECTING if self.current.connections == 0 else SinkState.RECONNECTING,
        )

    def connected(self) -> None:
        self.current = replace(
            self.current,
            state=SinkState.CONNECTED,
            last_error=None,
            connections=self.current.connections + (self.current.state != SinkState.CONNECTED),
        )

    def succeeded(self) -> None:
        self.connected()
        self.current = replace(self.current, last_success=utc_now(), consecutive_failures=0)

    def failed(self, error: Exception) -> None:
        # Exception class is useful without risking a credential-bearing DSN/message.
        self.current = replace(
            self.current,
            state=SinkState.DISCONNECTED,
            last_error=type(error).__name__,
            failures=self.current.failures + 1,
            consecutive_failures=self.current.consecutive_failures + 1,
        )

    def stopped(self) -> None:
        self.current = replace(self.current, state=SinkState.DISCONNECTED)
