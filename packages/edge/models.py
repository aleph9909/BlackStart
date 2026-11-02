"""Transport-independent output contract for later consumers, with honest clock domains."""

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum

from packages.protocols.tags import DataType, Scalar


def utc_now() -> datetime:
    return datetime.now(UTC)


def positive(name: str, value: float) -> None:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be positive and finite")


class SourceProtocol(Enum):
    OPC_UA = "OPC_UA"
    MODBUS_TCP = "MODBUS_TCP"


class EdgeQuality(Enum):
    GOOD = "GOOD"
    UNCERTAIN = "UNCERTAIN"
    BAD = "BAD"
    UNAVAILABLE = "UNAVAILABLE"
    COMMUNICATION_ERROR = "COMMUNICATION_ERROR"
    DEVICE_ERROR = "DEVICE_ERROR"


class SourceClock(Enum):
    SIMULATION_EPOCH = "simulation_epoch_2000_utc"
    NOT_PROVIDED = "not_provided"


@dataclass(frozen=True)
class PointSpec:
    canonical_name: str
    data_type: DataType
    engineering_unit: str
    classification: str


@dataclass(frozen=True)
class SourceMetadata:
    address: str
    generation: int
    clock: SourceClock
    raw_status: int | None = None
    server_timestamp: datetime | None = None
    error: str | None = None


@dataclass(frozen=True)
class TelemetryRecord:
    canonical_name: str
    value: Scalar | None
    data_type: DataType
    engineering_unit: str
    classification: str
    source_protocol: SourceProtocol
    source_endpoint: str
    source_timestamp: datetime | None
    observed_timestamp: datetime
    quality: EdgeQuality
    metadata: SourceMetadata
    sequence: int = 0

    def __post_init__(self) -> None:
        for stamp in (self.observed_timestamp, self.source_timestamp):
            if stamp is not None and stamp.utcoffset() is None:
                raise ValueError("timestamps must be timezone-aware")
        if self.quality == EdgeQuality.GOOD and self.value is None:
            raise ValueError("GOOD cannot represent a missing value")

    @property
    def event_id(self) -> str:
        """Exact event identity within a source generation; independent of arrival order.

        UA uses native source time. A source without one uses the exact observation time,
        not a value-only or rounded-time heuristic. Different transports never alias.
        """
        identity = [
            self.canonical_name,
            self.source_protocol.value,
            self.source_endpoint,
            self.metadata.generation,
            (self.source_timestamp or self.observed_timestamp).isoformat(),
            self.data_type.value,
            self.value,
            self.quality.value,
            self.metadata.raw_status,
        ]
        return hashlib.sha256(json.dumps(identity, allow_nan=False).encode()).hexdigest()

    def to_dict(self) -> dict[str, object]:
        """JSON-ready Phase 5 boundary; no protocol node/register objects leak through."""
        return {
            "schema_version": 1,
            "canonical_name": self.canonical_name,
            "value": self.value,
            "data_type": self.data_type.value,
            "engineering_unit": self.engineering_unit,
            "classification": self.classification,
            "source_protocol": self.source_protocol.value,
            "source_endpoint": self.source_endpoint,
            "source_timestamp": self.source_timestamp.isoformat()
            if self.source_timestamp
            else None,
            "observed_timestamp": self.observed_timestamp.isoformat(),
            "quality": self.quality.value,
            "sequence": self.sequence,
            "event_id": self.event_id,
            "source_metadata": {
                "address": self.metadata.address,
                "generation": self.metadata.generation,
                "clock": self.metadata.clock.value,
                "raw_status": self.metadata.raw_status,
                "server_timestamp": (
                    self.metadata.server_timestamp.isoformat()
                    if self.metadata.server_timestamp
                    else None
                ),
                "error": self.metadata.error,
            },
        }
