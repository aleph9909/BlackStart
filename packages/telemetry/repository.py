"""Explicit PostgreSQL transactions, migrations, history and durable outbox state."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from importlib.resources import files

import asyncpg

from packages.edge.models import SourceProtocol, TelemetryRecord
from packages.telemetry.config import DatabaseConfig, count
from packages.telemetry.serialization import deserialize, serialize, typed_values
from packages.telemetry.topics import topic

DB_ERRORS = (
    OSError,
    TimeoutError,
    asyncpg.PostgresConnectionError,
    asyncpg.InterfaceError,
    asyncpg.CannotConnectNowError,
    asyncpg.TooManyConnectionsError,
    asyncpg.AdminShutdownError,
    asyncpg.CrashShutdownError,
)


@dataclass(frozen=True)
class HistoricalEvent:
    database_id: int
    ingested_at: datetime
    record: TelemetryRecord


@dataclass(frozen=True)
class OutboxEntry:
    id: int
    topic: str
    payload: bytes
    created_at: datetime | None = None


@dataclass(frozen=True)
class OutboxStats:
    pending: int
    oldest_created_at: datetime | None


def _integer(row: asyncpg.Record, key: str) -> int:
    value: object = row[key]
    if type(value) is not int:
        raise ValueError(f"invalid stored {key}")
    return value


def _text(row: asyncpg.Record, key: str) -> str:
    value: object = row[key]
    if not isinstance(value, str):
        raise ValueError(f"invalid stored {key}")
    return value


def _bytes(row: asyncpg.Record) -> bytes:
    value: object = row["payload"]
    if not isinstance(value, bytes):
        raise ValueError("invalid stored payload")
    return value


class TelemetryRepository:
    def __init__(self, config: DatabaseConfig) -> None:
        self.config = config
        self.pool: asyncpg.Pool[asyncpg.Record] | None = None
        self._initialize_lock = asyncio.Lock()
        self._initialized = False

    async def initialize(self) -> None:
        async with self._initialize_lock:
            if self._initialized:
                return
            if self.pool is None:
                self.pool = await asyncpg.create_pool(
                    self.config.dsn,
                    min_size=0,
                    max_size=4,
                    timeout=self.config.timeout_s,
                    command_timeout=self.config.timeout_s,
                    server_settings={"search_path": self.config.schema + ",pg_catalog"},
                )
            assert self.pool is not None
            async with (
                self._connection(initializing=True) as connection,
                connection.transaction(),
            ):
                # Migration DDL/checksum updates serialize across service instances.
                await connection.execute("SELECT pg_advisory_xact_lock(2026110501)")
                await connection.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.config.schema}"')
                await connection.execute(
                    "CREATE TABLE IF NOT EXISTS schema_migrations "
                    "(version INTEGER PRIMARY KEY, checksum TEXT NOT NULL)"
                )
                migration = (
                    files("packages.telemetry")
                    .joinpath("migrations/0001_phase5_telemetry.sql")
                    .read_text()
                )
                checksum = hashlib.sha256(migration.encode()).hexdigest()
                versions = await connection.fetch("SELECT version, checksum FROM schema_migrations")
                if any(_integer(v, "version") != 1 for v in versions):
                    raise ValueError("unsupported database schema version")
                if versions:
                    if _text(versions[0], "checksum") != checksum:
                        raise ValueError("database migration checksum mismatch")
                else:
                    await connection.execute(migration)
                    await connection.execute(
                        "INSERT INTO schema_migrations VALUES (1, $1)", checksum
                    )
            self._initialized = True

    @asynccontextmanager
    async def _connection(
        self, *, initializing: bool = False
    ) -> AsyncIterator[asyncpg.pool.PoolConnectionProxy[asyncpg.Record]]:
        if self.pool is None or (not self._initialized and not initializing):
            raise RuntimeError("repository must be initialized")
        try:
            async with self.pool.acquire(timeout=self.config.timeout_s) as connection:
                try:
                    yield connection
                except BaseException:
                    # Never recycle a lease interrupted by an error/cancellation. In
                    # particular asyncpg can retain a corrupt protocol state after
                    # server termination (upstream issue MagicStack/asyncpg#1069).
                    with suppress(asyncpg.InterfaceError):
                        connection.terminate()
                    raise
        except asyncpg.InternalClientError as error:
            # This specific driver protocol failure is a lost connection, not a
            # SQL/data error. Other internal/programming failures still surface.
            if re.fullmatch(
                r"cannot switch to state \d+; another operation \(\d+\) is in progress",
                str(error),
            ):
                raise ConnectionError("PostgreSQL protocol connection invalidated") from error
            raise

    async def store(self, record: TelemetryRecord) -> bool:
        payload = serialize(record)
        destination = topic(record.canonical_name, record.source_protocol)
        double, boolean, text = typed_values(record)
        metadata = record.metadata
        async with (
            self._connection() as connection,
            connection.transaction(),
        ):
            inserted = await connection.fetchval(
                """INSERT INTO telemetry_events (
                    event_id, schema_version, canonical_name, data_type,
                    value_double, value_boolean, value_text, engineering_unit, classification,
                    quality, source_protocol, source_endpoint, source_timestamp,
                    observed_timestamp, source_generation, source_address, source_clock,
                    raw_status, server_timestamp, source_error, edge_sequence
                ) VALUES (
                    $1, 1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
                    $13, $14, $15, $16, $17, $18, $19, $20
                ) ON CONFLICT (event_id) DO NOTHING RETURNING id""",
                record.event_id,
                record.canonical_name,
                record.data_type.value,
                double,
                boolean,
                text,
                record.engineering_unit,
                record.classification,
                record.quality.value,
                record.source_protocol.value,
                record.source_endpoint,
                record.source_timestamp,
                record.observed_timestamp,
                metadata.generation,
                metadata.address,
                metadata.clock.value,
                metadata.raw_status,
                metadata.server_timestamp,
                metadata.error,
                record.sequence,
            )
            if inserted is None:
                return False
            await connection.execute(
                "INSERT INTO mqtt_outbox (event_id, topic, payload) VALUES ($1, $2, $3)",
                record.event_id,
                destination,
                payload,
            )
        return True

    async def pending(self, limit: int) -> list[OutboxEntry]:
        count("outbox batch", limit, 1024)
        async with self._connection() as connection:
            rows = await connection.fetch(
                "SELECT id, topic, payload, created_at FROM mqtt_outbox "
                "WHERE published_at IS NULL ORDER BY id LIMIT $1",
                limit,
            )
        entries = []
        for row in rows:
            created: object = row["created_at"]
            if not isinstance(created, datetime):
                raise ValueError("invalid outbox creation timestamp")
            entries.append(
                OutboxEntry(_integer(row, "id"), _text(row, "topic"), _bytes(row), created)
            )
        return entries

    async def outbox_stats(self) -> OutboxStats:
        """Sample pending-index rows only; never called by the HTTP scrape handler."""
        async with self._connection() as connection:
            row = await connection.fetchrow(
                "SELECT count(*) AS count, min(created_at) AS oldest "
                "FROM mqtt_outbox WHERE published_at IS NULL"
            )
        assert row is not None
        oldest: object = row["oldest"]
        if oldest is not None and not isinstance(oldest, datetime):
            raise ValueError("invalid oldest outbox timestamp")
        return OutboxStats(_integer(row, "count"), oldest)

    async def pending_count(self) -> int:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                "SELECT count(*) AS count FROM mqtt_outbox WHERE published_at IS NULL"
            )
        assert row is not None
        return _integer(row, "count")

    async def begin_attempt(self, entry: OutboxEntry) -> None:
        async with self._connection() as connection:
            await connection.execute(
                "UPDATE mqtt_outbox SET attempt_count = attempt_count + 1 WHERE id = $1", entry.id
            )

    async def failed_attempt(self, entry: OutboxEntry, error: Exception) -> None:
        async with self._connection() as connection:
            await connection.execute(
                "UPDATE mqtt_outbox SET last_error = $2 WHERE id = $1",
                entry.id,
                type(error).__name__,
            )

    async def published(self, entry: OutboxEntry) -> None:
        async with self._connection() as connection:
            await connection.execute(
                "UPDATE mqtt_outbox SET published_at = clock_timestamp(), last_error = NULL "
                "WHERE id = $1",
                entry.id,
            )

    async def _history(
        self, where: str, arguments: list[object], limit: int, *, latest: bool = False
    ) -> list[HistoricalEvent]:
        count("history limit", limit, 10000)
        arguments.append(limit)
        # where/order are internal SQL fragments; caller values always remain parameters.
        order = "DESC" if latest else "ASC"
        async with self._connection() as connection:
            rows = await connection.fetch(
                "SELECT e.id, e.ingested_at, o.payload FROM telemetry_events e "
                "JOIN mqtt_outbox o USING (event_id) WHERE "
                + where
                + f" ORDER BY e.observed_timestamp {order}, e.id {order} LIMIT ${len(arguments)}",
                *arguments,
            )
        result = []
        for row in rows:
            ingested: object = row["ingested_at"]
            if not isinstance(ingested, datetime):
                raise ValueError("invalid ingestion timestamp")
            result.append(HistoricalEvent(_integer(row, "id"), ingested, deserialize(_bytes(row))))
        return result

    @staticmethod
    def _interval(start: datetime, end: datetime) -> None:
        if start.utcoffset() is None or end.utcoffset() is None or end <= start:
            raise ValueError("history requires an aware increasing interval")

    async def history(
        self,
        name: str,
        start: datetime,
        end: datetime,
        *,
        source: SourceProtocol | None = None,
        limit: int = 100,
    ) -> list[HistoricalEvent]:
        self._interval(start, end)
        where = "e.canonical_name = $1 AND e.observed_timestamp >= $2 AND e.observed_timestamp < $3"
        args: list[object] = [name, start, end]
        if source is not None:
            where += " AND e.source_protocol = $4"
            args.append(source.value)
        return await self._history(where, args, limit)

    async def latest(
        self, name: str, *, source: SourceProtocol | None = None
    ) -> HistoricalEvent | None:
        where, args = "e.canonical_name = $1", [name]
        if source is not None:
            where += " AND e.source_protocol = $2"
            args.append(source.value)
        events = await self._history(where, list(args), 1, latest=True)
        return events[0] if events else None

    async def recent_alarms(self, since: datetime, *, limit: int = 100) -> list[HistoricalEvent]:
        if since.utcoffset() is None:
            raise ValueError("aware alarm query timestamp required")
        return await self._history(
            "e.canonical_name LIKE 'alarm.%' AND e.observed_timestamp >= $1",
            [since],
            limit,
            latest=True,
        )

    async def by_source(
        self, source: SourceProtocol, start: datetime, end: datetime, *, limit: int = 100
    ) -> list[HistoricalEvent]:
        self._interval(start, end)
        return await self._history(
            "e.source_protocol = $1 AND e.observed_timestamp >= $2 AND e.observed_timestamp < $3",
            [source.value, start, end],
            limit,
        )

    async def close(self) -> None:
        if self.pool is not None:
            try:
                async with asyncio.timeout(self.config.timeout_s):
                    await self.pool.close()
            except TimeoutError:
                self.pool.terminate()
            self.pool = None
            self._initialized = False
