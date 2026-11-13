"""Bounded SELECTs over the investigator projection, never the writer repository."""

from contextlib import suppress
from typing import Literal, Protocol
from urllib.parse import urlsplit

import asyncpg

from packages.edge.models import EdgeQuality, SourceClock, SourceProtocol
from packages.protocols.identity import SIMULATION_EPOCH
from packages.protocols.modbus_map import OWNER_CODES, STATE_CODES
from services.ai_investigator.models import Observation, Window

MAX_ROWS = 24
STALE_AFTER_S = 30
# Canonical string tags are enum/state/ownership fields. Free text is never sent upstream.
SAFE_SCALARS = frozenset({*STATE_CODES, *OWNER_CODES, "NONE"})

_HISTORY = """
SELECT event_id, canonical_name, value_double, value_boolean, left(value_text, 64) AS value_text,
       engineering_unit, classification, data_type, quality, source_protocol,
       left(source_endpoint, 256) AS source_endpoint,
       source_run_id, source_generation, source_timestamp, observed_timestamp, ingested_at,
       mqtt_marked_published_at, source_clock
FROM blackstart.investigator_observations
WHERE canonical_name = $1 AND observed_timestamp >= $2 AND observed_timestamp < $3
AND source_protocol = $4 AND ($5::text IS NULL OR source_run_id = $5)
"""


class History(Protocol):
    async def observations(
        self,
        window: Window,
        name: str,
        source: SourceProtocol,
        limit: int,
        mode: Literal["latest", "earliest", "recent"],
    ) -> tuple[list[Observation], bool]: ...


def endpoint_identity(value: str) -> str:
    """Preserve host and port while discarding userinfo, query and fragment."""
    try:
        address = urlsplit(value)
        if address.scheme not in {"opc.tcp", "modbus.tcp", "modbus", "tcp"} or not address.hostname:
            return "[unrecognized endpoint]"
        host = f"[{address.hostname}]" if ":" in address.hostname else address.hostname
        port = f":{address.port}" if address.port else ""
        # Endpoint paths can carry secrets. Never forward arbitrary path text.
        path = (
            address.path
            if address.path == "/blackstart/"
            or (
                address.path.startswith("/device/")
                and address.path.removeprefix("/device/").isascii()
                and address.path.removeprefix("/device/").isdigit()
                and len(address.path) <= 11
            )
            else ""
        )
        return f"{address.scheme}://{host}{port}{path}"
    except ValueError:
        return "[invalid endpoint]"


class HistoryConfigurationError(ValueError):
    """A connected historian used an incorrect role."""


class PostgresHistory:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    async def observations(
        self,
        window: Window,
        name: str,
        source: SourceProtocol,
        limit: int,
        mode: Literal["latest", "earliest", "recent"],
    ) -> tuple[list[Observation], bool]:
        latest = mode == "latest"
        if not 1 <= limit <= MAX_ROWS or (latest and limit != 1):
            raise ValueError("invalid history row limit")
        order = "ASC" if mode == "earliest" else "DESC"
        query = _HISTORY + f" ORDER BY observed_timestamp {order}, id {order} LIMIT $6"
        connection = await asyncpg.connect(
            self._dsn,
            timeout=3,
            command_timeout=3,
            server_settings={"statement_timeout": "2000", "search_path": "pg_catalog"},
        )
        try:
            async with connection.transaction(readonly=True):
                if await connection.fetchval("SELECT current_user") != "blackstart_investigator":
                    raise HistoryConfigurationError(
                        "historian requires the dedicated investigator login"
                    )
                rows = await connection.fetch(
                    query,
                    name,
                    window.start,
                    window.end,
                    source.value,
                    str(window.source_run_id) if window.source_run_id else None,
                    limit if latest else limit + 1,
                )
        finally:
            with suppress(asyncpg.PostgresError, OSError, TimeoutError):
                await connection.close(timeout=1)
        selected = rows[:limit]
        if mode != "earliest":
            selected.reverse()
        return [_observation(row, window) for row in selected], len(rows) > limit


def _observation(row: asyncpg.Record, window: Window) -> Observation:
    quality = EdgeQuality(row["quality"])
    source = SourceProtocol(row["source_protocol"])
    value = next(
        (
            row[key]
            for key in ("value_double", "value_boolean", "value_text")
            if row[key] is not None
        ),
        None,
    )
    unexpected = isinstance(value, str) and value not in SAFE_SCALARS
    source_time = row["source_timestamp"]
    clock = SourceClock(row["source_clock"])
    age = (window.end - row["observed_timestamp"]).total_seconds()
    return Observation(
        event_id=row["event_id"],
        canonical_name=row["canonical_name"],
        value=None if unexpected else value,
        engineering_unit=row["engineering_unit"],
        classification=row["classification"],
        data_type=row["data_type"],
        quality=quality,
        source_protocol=source,
        source_endpoint=endpoint_identity(row["source_endpoint"]),
        source_run_id=row["source_run_id"],
        source_generation=row["source_generation"],
        source_timestamp=source_time,
        observed_timestamp=row["observed_timestamp"],
        ingested_at=row["ingested_at"],
        mqtt_marked_published_at=row["mqtt_marked_published_at"],
        source_clock=clock.value,
        simulation_time_s=(
            (source_time - SIMULATION_EPOCH).total_seconds()
            if source_time is not None
            and source == SourceProtocol.OPC_UA
            and clock == SourceClock.SIMULATION_EPOCH
            else None
        ),
        age_at_window_end_s=age,
        freshness="old_observation" if age > STALE_AFTER_S else "recently_observed",
        value_status=(
            "unexpected_scalar"
            if unexpected
            else "reported"
            if quality == EdgeQuality.GOOD
            else "qualified"
            if quality == EdgeQuality.UNCERTAIN
            else "unusable"
        ),
    )
