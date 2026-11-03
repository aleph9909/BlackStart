"""Stable telemetry-only namespace; canonical identity precedes source suffix."""

import re

from packages.edge.models import SourceProtocol

PREFIX = "blackstart/v1/telemetry/"
SOURCES = {SourceProtocol.OPC_UA: "opcua", SourceProtocol.MODBUS_TCP: "modbus"}


def topic(canonical_name: str, source: SourceProtocol) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*", canonical_name):
        raise ValueError("invalid canonical topic segments")
    result = PREFIX + canonical_name.replace(".", "/") + "/" + SOURCES[source]
    if len(result.encode()) > 65535:
        raise ValueError("MQTT topic exceeds protocol limit")
    return result
