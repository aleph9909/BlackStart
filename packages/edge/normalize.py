"""Boundary validation, native status mapping, and scalar normalization."""

import math
from datetime import datetime

from asyncua import ua
from asyncua.ua.status_codes import StatusCodes

from packages.edge.models import (
    EdgeQuality,
    PointSpec,
    SourceClock,
    SourceMetadata,
    SourceProtocol,
    TelemetryRecord,
)
from packages.protocols.modbus_map import Register
from packages.protocols.tags import DataType, Scalar


def opcua_quality(code: int | None) -> EdgeQuality:
    if code is None or code & 0xFFFF0000 == StatusCodes.BadNoData:
        return EdgeQuality.UNAVAILABLE
    severity = code & 0xC0000000
    return {0: EdgeQuality.GOOD, 0x40000000: EdgeQuality.UNCERTAIN}.get(severity, EdgeQuality.BAD)


def modbus_quality(exception_code: int) -> EdgeQuality:
    # Phase 3's exception 04 means unavailable or unrepresentable model observations.
    return EdgeQuality.UNAVAILABLE if exception_code == 4 else EdgeQuality.DEVICE_ERROR


def scalar(value: object, dtype: DataType) -> Scalar | None:
    if dtype == DataType.DOUBLE and type(value) is float and math.isfinite(value):
        return value
    if dtype == DataType.BOOLEAN and type(value) is bool:
        return value
    if dtype == DataType.STRING and isinstance(value, str):
        return value
    return None


def record(
    spec: PointSpec,
    value: Scalar | None,
    quality: EdgeQuality,
    protocol: SourceProtocol,
    endpoint: str,
    observed: datetime,
    metadata: SourceMetadata,
    source_time: datetime | None = None,
) -> TelemetryRecord:
    return TelemetryRecord(
        spec.canonical_name,
        value,
        spec.data_type,
        spec.engineering_unit,
        spec.classification,
        protocol,
        endpoint,
        source_time,
        observed,
        quality,
        metadata,
    )


def from_opcua(
    spec: PointSpec,
    dv: ua.DataValue,
    endpoint: str,
    generation: int,
    observed: datetime,
) -> TelemetryRecord:
    code = dv.StatusCode.value if dv.StatusCode is not None else None
    quality = opcua_quality(code)
    value = scalar(dv.Value.Value if dv.Value is not None else None, spec.data_type)
    expected_type = {
        DataType.DOUBLE: ua.VariantType.Double,
        DataType.BOOLEAN: ua.VariantType.Boolean,
        DataType.STRING: ua.VariantType.String,
    }[spec.data_type]
    valid_type = dv.Value is not None and dv.Value.VariantType == expected_type
    error = None
    if quality in (EdgeQuality.GOOD, EdgeQuality.UNCERTAIN) and (value is None or not valid_type):
        quality = EdgeQuality.BAD
        error = "invalid scalar payload or wire type"
    if quality in (EdgeQuality.BAD, EdgeQuality.UNAVAILABLE):
        value = None
    return record(
        spec,
        value,
        quality,
        SourceProtocol.OPC_UA,
        endpoint,
        observed,
        SourceMetadata(
            spec.canonical_name,
            generation,
            SourceClock.SIMULATION_EPOCH
            if dv.SourceTimestamp is not None
            else SourceClock.NOT_PROVIDED,
            code,
            dv.ServerTimestamp,
            error,
        ),
        dv.SourceTimestamp,
    )


def decode_register(raw: int, register: Register) -> Scalar:
    if type(raw) is not int or not 0 <= raw <= 65535:
        raise ValueError("invalid unsigned register")
    if register.codes is not None:
        for value, code in register.codes.items():
            if raw == code:
                return value
        raise ValueError("unknown state/owner code")
    if register.tag == "pump.p101.command" and raw > 10000:
        raise ValueError("applied speed is outside 0-100 %")
    return raw * register.scale
