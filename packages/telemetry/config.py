"""Small explicit development configuration; credentials never enter repr output."""

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from packages.edge.health import Backoff
from packages.edge.models import positive


def count(name: str, value: int, maximum: int = 2**31 - 1) -> None:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"invalid {name}")


@dataclass(frozen=True)
class DatabaseConfig:
    dsn: str = field(repr=False)
    schema: str = "blackstart"
    timeout_s: float = 2.0
    backoff: Backoff = field(default_factory=Backoff)

    def __post_init__(self) -> None:
        if urlsplit(self.dsn).scheme not in ("postgres", "postgresql"):
            raise ValueError("PostgreSQL DSN required")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", self.schema):
            raise ValueError("invalid database schema")
        positive("database timeout", self.timeout_s)


@dataclass(frozen=True)
class MqttConfig:
    host: str = "127.0.0.1"
    port: int = 1883
    client_id: str = "blackstart-telemetry"
    qos: int = 1
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    timeout_s: float = 2.0
    backoff: Backoff = field(default_factory=Backoff)

    def __post_init__(self) -> None:
        if not self.host or not self.client_id:
            raise ValueError("MQTT host and client ID are required")
        count("MQTT port", self.port, 65535)
        if type(self.qos) is not int or self.qos != 1:
            raise ValueError("transactional outbox requires MQTT QoS 1")
        positive("MQTT timeout", self.timeout_s)


@dataclass(frozen=True)
class PipelineConfig:
    ingress_capacity: int = 1024
    outbox_batch_size: int = 64
    publish_interval_s: float = 0.2
    drain_timeout_s: float = 5.0

    def __post_init__(self) -> None:
        count("ingress capacity", self.ingress_capacity)
        count("outbox batch size", self.outbox_batch_size, 1024)
        positive("publication interval", self.publish_interval_s)
        positive("drain timeout", self.drain_timeout_s)
