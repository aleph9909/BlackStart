"""Normalized contracts, quality, bounded memory, replay identity and retry math."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from asyncua import ua

from packages.edge.buffer import BufferClosed, EdgeBuffer
from packages.edge.catalog import READ_ONLY_POINTS
from packages.edge.dedupe import EventDeduplicator
from packages.edge.gateway import EdgeGateway
from packages.edge.health import Backoff
from packages.edge.modbus_source import ModbusConfig
from packages.edge.models import EdgeQuality, SourceClock, SourceMetadata, SourceProtocol
from packages.edge.normalize import decode_register, from_opcua, modbus_quality, record
from packages.edge.opcua_source import OpcUaConfig
from packages.protocols.modbus_map import INPUT_REGISTERS

NOW = datetime(2026, 11, 2, tzinfo=UTC)
SOURCE = datetime(2000, 1, 1, tzinfo=UTC)


def sample(
    *,
    value=16.0,
    quality=EdgeQuality.GOOD,
    protocol=SourceProtocol.OPC_UA,
    source_time=SOURCE,
    observed=NOW,
    generation=1,
):
    return record(
        READ_ONLY_POINTS["pump.p101.flow"],
        value,
        quality,
        protocol,
        "test://source",
        observed,
        SourceMetadata("pump.p101.flow", generation, SourceClock.SIMULATION_EPOCH),
        source_time,
    )


@pytest.mark.parametrize(
    "status,quality",
    [
        (ua.StatusCodes.Good, EdgeQuality.GOOD),
        (ua.StatusCodes.Uncertain, EdgeQuality.UNCERTAIN),
        (ua.StatusCodes.Bad, EdgeQuality.BAD),
        (ua.StatusCodes.BadNoData, EdgeQuality.UNAVAILABLE),
    ],
)
def test_opcua_normalization_preserves_native_status_time_type_and_units(status, quality):
    spec = READ_ONLY_POINTS["pump.p101.flow"]
    dv = ua.DataValue(
        ua.Variant(16.0),
        StatusCode=ua.StatusCode(status),
        SourceTimestamp=SOURCE,
        ServerTimestamp=NOW,
    )
    item = from_opcua(spec, dv, "opc.tcp://local/", 1, NOW + timedelta(seconds=1))
    assert item.quality == quality
    assert item.value == (16 if quality in (EdgeQuality.GOOD, EdgeQuality.UNCERTAIN) else None)
    assert item.data_type == spec.data_type and item.engineering_unit == "kg/s"
    assert item.source_timestamp == SOURCE
    assert item.observed_timestamp == NOW + timedelta(seconds=1)
    assert item.metadata.raw_status == status
    assert item.metadata.server_timestamp == NOW
    assert json.loads(json.dumps(item.to_dict()))["source_timestamp"] == SOURCE.isoformat()


@pytest.mark.parametrize("value", [float("nan"), float("inf"), [16.0], "16", True, None])
def test_invalid_good_opcua_payload_is_not_valid_telemetry(value):
    item = from_opcua(
        READ_ONLY_POINTS["pump.p101.flow"], ua.DataValue(ua.Variant(value)), "ua", 1, NOW
    )
    assert item.quality == EdgeQuality.BAD and item.value is None


@pytest.mark.parametrize(
    "code,quality",
    [(4, EdgeQuality.UNAVAILABLE), (2, EdgeQuality.DEVICE_ERROR), (11, EdgeQuality.DEVICE_ERROR)],
)
def test_modbus_exception_classes(code, quality):
    assert modbus_quality(code) == quality


@pytest.mark.parametrize(
    "index,raw,expected",
    [
        (0, 1600, 16.0),
        (1, 1280, 12.8),
        (2, 12557, 125.57),
        (3, 8000, 80.0),
        (4, 2, "RUNNING"),
        (5, 1, "MANUAL"),
    ],
)
def test_modbus_decodes_shared_register_semantics(index, raw, expected):
    actual = decode_register(raw, INPUT_REGISTERS[index])
    assert actual == (pytest.approx(expected) if isinstance(expected, float) else expected)


@pytest.mark.parametrize(
    "index,raw", [(0, -1), (0, 65536), (0, True), (4, 99), (5, 99), (3, 10001)]
)
def test_modbus_invalid_encoding_rejected(index, raw):
    with pytest.raises(ValueError):
        decode_register(raw, INPUT_REGISTERS[index])


def test_exact_replay_dedupe_retains_time_quality_protocol_and_generation_changes():
    dedupe = EventDeduplicator(10)
    item = sample()
    assert dedupe.accept(item)
    assert not dedupe.accept(replace(item, observed_timestamp=NOW + timedelta(seconds=2)))
    assert dedupe.accept(sample(source_time=SOURCE + timedelta(seconds=1)))
    assert dedupe.accept(sample(quality=EdgeQuality.UNCERTAIN))
    assert dedupe.accept(sample(protocol=SourceProtocol.MODBUS_TCP, source_time=None))
    assert dedupe.accept(
        sample(
            protocol=SourceProtocol.MODBUS_TCP,
            source_time=None,
            observed=NOW + timedelta(seconds=1),
        )
    )
    assert dedupe.accept(sample(generation=2))
    assert dedupe.duplicate_records == 1


def test_dedupe_window_is_bounded_and_eviction_allows_old_replays():
    dedupe = EventDeduplicator(2)
    first = sample()
    for i in range(3):
        assert dedupe.accept(sample(source_time=SOURCE + timedelta(seconds=i)))
    assert dedupe.evicted_keys == 1
    assert dedupe.accept(first)


def test_fifo_drop_oldest_counter_and_close_drains_then_wakes_consumers():
    async def check():
        buffer = EdgeBuffer(2)
        for i in range(100):
            buffer.put(replace(sample(), sequence=i))
        assert len(buffer) == 2 and buffer.dropped_records == 98
        buffer.close()
        assert [(await buffer.get()).sequence, (await buffer.get()).sequence] == [98, 99]
        with pytest.raises(BufferClosed):
            await buffer.get()
        with pytest.raises(BufferClosed):
            buffer.put(sample())
        empty = EdgeBuffer()
        waiting = [asyncio.create_task(empty.get()) for _ in range(2)]
        await asyncio.sleep(0)
        empty.close()
        results = await asyncio.gather(*waiting, return_exceptions=True)
        assert all(isinstance(r, BufferClosed) for r in results)

    asyncio.run(check())


def test_async_producer_and_consumer_and_cancelled_waiter_do_not_lose_next_item():
    async def check():
        buffer = EdgeBuffer(2)
        waiting = asyncio.create_task(buffer.get())
        await asyncio.sleep(0)
        buffer.put(sample())
        assert await waiting == sample()
        cancelled = asyncio.create_task(buffer.get())
        await asyncio.sleep(0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        buffer.put(sample(value=20.0))
        assert (await buffer.get()).value == 20

    asyncio.run(check())


def test_backoff_is_deterministic_bounded_and_does_not_overflow():
    assert [Backoff().delay(i) for i in range(1, 8)] == [1, 2, 4, 5, 5, 5, 5]
    assert Backoff().delay(1000000) == 5
    with pytest.raises(ValueError):
        Backoff().delay(0)


@pytest.mark.parametrize(
    "factory",
    [
        lambda: EdgeBuffer(0),
        lambda: EventDeduplicator(0),
        lambda: OpcUaConfig(queue_size=0),
        lambda: OpcUaConfig(publishing_interval_ms=float("nan")),
        lambda: ModbusConfig(polling_interval_s=0),
        lambda: ModbusConfig(device_id=0),
        lambda: Backoff(initial_s=0),
        lambda: Backoff(initial_s=2, maximum_s=1),
    ],
)
def test_invalid_configuration(factory):
    with pytest.raises(ValueError):
        factory()


def test_record_rejects_naive_times_and_good_missing_value():
    with pytest.raises(ValueError):
        sample(observed=datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        sample(value=None)


@pytest.mark.parametrize(
    "variant_type,value",
    [(ua.VariantType.Float, 16.0), (ua.VariantType.Int32, 16), (ua.VariantType.Boolean, True)],
)
def test_opcua_wire_type_mismatch_is_bad(variant_type, value):
    item = from_opcua(
        READ_ONLY_POINTS["pump.p101.flow"],
        ua.DataValue(ua.Variant(value, variant_type)),
        "ua",
        1,
        NOW,
    )
    assert item.quality == EdgeQuality.BAD and item.value is None


def test_missing_native_timestamp_is_not_invented():
    item = from_opcua(
        READ_ONLY_POINTS["pump.p101.flow"], ua.DataValue(ua.Variant(16.0)), "ua", 1, NOW
    )
    assert item.source_timestamp is None and item.observed_timestamp == NOW
    assert item.metadata.clock == SourceClock.NOT_PROVIDED


def test_gateway_run_identity_is_fresh_and_shared_by_both_source_failure_paths():
    async def check():
        first, second = EdgeGateway(clock=lambda: NOW), EdgeGateway(clock=lambda: NOW)
        run_id = first.source_run_id
        assert UUID(run_id).version == UUID(second.source_run_id).version == 4
        assert run_id != second.source_run_id
        first.opcua._failure_records("disconnected")
        first.modbus._failure_records("disconnected")
        await first.stop()
        records = [r async for r in first.records()]
        assert {r.source_protocol for r in records} == set(SourceProtocol)
        assert all(r.metadata.source_run_id == run_id for r in records)
        assert all(r.identity_version == 2 for r in records)
        assert all(r.quality == EdgeQuality.COMMUNICATION_ERROR for r in records)
        assert first.source_run_id == run_id
        await second.stop()

    asyncio.run(check())
