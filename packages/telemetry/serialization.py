"""Schema v1 with legacy v1 and acquisition-run v2 identities, encoded deterministically."""

import json
import math
from datetime import datetime

from packages.edge.models import (
    EdgeQuality,
    SourceClock,
    SourceMetadata,
    SourceProtocol,
    TelemetryRecord,
)
from packages.protocols.tags import DataType


def typed_values(record: TelemetryRecord) -> tuple[float | None, bool | None, str | None]:
    value = record.value
    if value is None:
        return None, None, None
    if record.data_type == DataType.DOUBLE and type(value) is float and math.isfinite(value):
        return value, None, None
    if record.data_type == DataType.BOOLEAN and type(value) is bool:
        return None, value, None
    if record.data_type == DataType.STRING and isinstance(value, str):
        return None, None, value
    raise ValueError("telemetry value does not match its declared scalar type")


def serialize(record: TelemetryRecord) -> bytes:
    typed_values(record)
    if record.sequence < 0 or record.metadata.generation < 0:
        raise ValueError("negative sequence/generation")
    payload = record.to_dict()

    # PostgreSQL text/JSON does not represent NUL characters. Reject before retry loops.
    def validate(value: object) -> None:
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("NUL is not representable in PostgreSQL text")
        if isinstance(value, dict):
            for item in value.values():
                validate(item)

    validate(payload)
    return json.dumps(
        payload, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")


def deserialize(payload: bytes) -> TelemetryRecord:
    """Restore the same record, including original timestamp offsets and event identity."""
    decoded: object = json.loads(payload)

    def mapping(value: object) -> dict[str, object]:
        if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
            raise ValueError("invalid telemetry envelope")
        return dict(value)

    fields = mapping(decoded)
    metadata = mapping(fields["source_metadata"])

    def text(data: dict[str, object], key: str) -> str:
        value = data[key]
        if not isinstance(value, str):
            raise ValueError(f"invalid {key}")
        return value

    def integer(data: dict[str, object], key: str) -> int:
        value = data[key]
        if type(value) is not int:
            raise ValueError(f"invalid {key}")
        return value

    def stamp(data: dict[str, object], key: str) -> datetime | None:
        return None if data[key] is None else datetime.fromisoformat(text(data, key))

    if integer(fields, "schema_version") != 1:
        raise ValueError("unsupported telemetry schema")
    identity_version = integer(fields, "identity_version") if "identity_version" in fields else 1
    source_run_id = text(metadata, "source_run_id") if "source_run_id" in metadata else None
    if identity_version not in (1, 2) or (identity_version == 2) != (source_run_id is not None):
        raise ValueError("unsupported or inconsistent telemetry identity version")
    value = fields["value"]
    if value is not None and not isinstance(value, (float, bool, str)):
        raise ValueError("invalid scalar")
    observed = stamp(fields, "observed_timestamp")
    if observed is None:
        raise ValueError("observed timestamp is required")
    result = TelemetryRecord(
        text(fields, "canonical_name"),
        value,
        DataType(text(fields, "data_type")),
        text(fields, "engineering_unit"),
        text(fields, "classification"),
        SourceProtocol(text(fields, "source_protocol")),
        text(fields, "source_endpoint"),
        stamp(fields, "source_timestamp"),
        observed,
        EdgeQuality(text(fields, "quality")),
        SourceMetadata(
            text(metadata, "address"),
            integer(metadata, "generation"),
            SourceClock(text(metadata, "clock")),
            None if metadata["raw_status"] is None else integer(metadata, "raw_status"),
            stamp(metadata, "server_timestamp"),
            None if metadata["error"] is None else text(metadata, "error"),
            source_run_id,
        ),
        integer(fields, "sequence"),
    )
    typed_values(result)
    if result.event_id != text(fields, "event_id"):
        raise ValueError("telemetry identity mismatch")
    return result
