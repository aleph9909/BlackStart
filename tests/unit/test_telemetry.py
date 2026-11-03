"""Transport/storage contracts preserve edge truth without introducing command semantics."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from packages.edge.models import (
    EdgeQuality,
    SourceClock,
    SourceMetadata,
    SourceProtocol,
    TelemetryRecord,
)
from packages.protocols.tags import DataType
from packages.telemetry.config import DatabaseConfig, MqttConfig, PipelineConfig
from packages.telemetry.health import HealthTracker, SinkState
from packages.telemetry.pipeline import TelemetryPipeline
from packages.telemetry.serialization import deserialize, serialize, typed_values
from packages.telemetry.topics import topic


def sample(**changes):
    item = TelemetryRecord(
        "pump.p101.flow",
        16.0,
        DataType.DOUBLE,
        "kg/s",
        "equipment observation",
        SourceProtocol.OPC_UA,
        "opc.tcp://127.0.0.1:4840/blackstart/",
        datetime(2000, 1, 1, tzinfo=UTC),
        datetime(2026, 11, 2, tzinfo=UTC),
        EdgeQuality.GOOD,
        SourceMetadata("pump.p101.flow", 1, SourceClock.SIMULATION_EPOCH, 0),
        42,
    )
    return replace(item, **changes)


@pytest.mark.parametrize(
    "name",
    [
        "plant.chws.temperature",
        "pump.p101.flow",
        "chiller.ch01.actual_cooling",
        "control.chws.output",
        "alarm.loss_of_flow",
    ],
)
def test_canonical_topic_conversion_and_source_distinction(name):
    prefix = "blackstart/v1/telemetry/" + name.replace(".", "/")
    assert topic(name, SourceProtocol.OPC_UA) == prefix + "/opcua"
    assert topic(name, SourceProtocol.MODBUS_TCP) == prefix + "/modbus"


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".pump",
        "pump.",
        "pump..flow",
        "pump/#",
        "pump.+",
        "Pump.flow",
        "pump. flow",
        "pump.\x00",
    ],
)
def test_topic_rejects_invalid_segments_and_wildcards(name):
    with pytest.raises(ValueError):
        topic(name, SourceProtocol.OPC_UA)


@pytest.mark.parametrize("quality", list(EdgeQuality))
def test_serialized_quality_identity_and_timestamp_contract(quality):
    value = 16.0 if quality in (EdgeQuality.GOOD, EdgeQuality.UNCERTAIN) else None
    record = sample(value=value, quality=quality)
    payload = serialize(record)
    assert payload == serialize(record)
    assert json.loads(payload) == record.to_dict()
    assert json.loads(payload)["schema_version"] == 1
    assert deserialize(payload) == record


@pytest.mark.parametrize(
    "dtype,value,expected",
    [
        (DataType.DOUBLE, 0.0, (0.0, None, None)),
        (DataType.BOOLEAN, False, (None, False, None)),
        (DataType.STRING, "RUNNING", (None, None, "RUNNING")),
    ],
)
def test_database_conversion_preserves_scalar_type(dtype, value, expected):
    record = sample(data_type=dtype, value=value)
    assert typed_values(record) == expected
    assert deserialize(serialize(record)) == record


@pytest.mark.parametrize(
    "dtype,value",
    [
        (DataType.DOUBLE, True),
        (DataType.DOUBLE, 16),
        (DataType.DOUBLE, float("nan")),
        (DataType.DOUBLE, float("inf")),
        (DataType.BOOLEAN, 1.0),
        (DataType.STRING, False),
    ],
)
def test_no_silent_scalar_coercion(dtype, value):
    with pytest.raises(ValueError):
        serialize(sample(data_type=dtype, value=value))


def test_native_timestamp_offsets_and_unsigned_status_survive_roundtrip():
    source = datetime(2000, 1, 1, tzinfo=timezone(timedelta(hours=5)))
    item = sample(
        source_timestamp=source,
        value=None,
        quality=EdgeQuality.BAD,
        metadata=SourceMetadata(
            "flow", 2, SourceClock.SIMULATION_EPOCH, 4294967295, datetime.now(UTC), "unavailable µ"
        ),
    )
    restored = deserialize(serialize(item))
    assert restored.event_id == item.event_id
    assert restored.source_timestamp.isoformat() == source.isoformat()
    assert restored.metadata.raw_status == 4294967295


def test_modbus_has_no_fabricated_source_timestamp_in_payload():
    item = sample(
        source_protocol=SourceProtocol.MODBUS_TCP,
        source_timestamp=None,
        metadata=SourceMetadata("FC4:0", 1, SourceClock.NOT_PROVIDED),
    )
    restored = deserialize(serialize(item))
    assert restored.source_timestamp is None
    assert restored.observed_timestamp == item.observed_timestamp


def test_envelope_version_and_identity_are_validated_on_history_decode():
    original = sample().to_dict()
    for change in ({"schema_version": 2}, {"event_id": "wrong"}, {"value": 20.0}):
        with pytest.raises(ValueError):
            deserialize(json.dumps({**original, **change}).encode())


@pytest.mark.parametrize(
    "factory",
    [
        lambda: DatabaseConfig("sqlite:///not-postgres"),
        lambda: DatabaseConfig("postgresql://local/db", schema='bad";DROP'),
        lambda: DatabaseConfig("postgresql://local/db", timeout_s=0),
        lambda: MqttConfig(port=0),
        lambda: MqttConfig(port=65536),
        lambda: MqttConfig(qos=0),
        lambda: MqttConfig(qos=2),
        lambda: MqttConfig(client_id=""),
        lambda: PipelineConfig(ingress_capacity=0),
        lambda: PipelineConfig(outbox_batch_size=1025),
        lambda: PipelineConfig(publish_interval_s=0),
        lambda: PipelineConfig(drain_timeout_s=float("nan")),
    ],
)
def test_configuration_validation(factory):
    with pytest.raises(ValueError):
        factory()


def test_credential_configuration_is_not_exposed_in_repr():
    assert "secret" not in repr(DatabaseConfig("postgresql://name:secret@local/db"))
    assert "secret" not in repr(MqttConfig(password="secret"))


def test_health_transitions_keep_commit_publish_time_separate_from_connect():
    health = HealthTracker()
    health.attempting()
    assert health.current.state == SinkState.CONNECTING
    health.connected()
    assert health.current.last_success is None
    health.succeeded()
    at = health.current.last_success
    health.failed(ConnectionError("secret-bearing detail"))
    assert health.current.state == SinkState.DISCONNECTED
    assert health.current.failures == 1 and health.current.last_success == at
    assert health.current.last_error == "ConnectionError"
    health.attempting()
    assert health.current.state == SinkState.RECONNECTING
    health.succeeded()
    assert health.current.connections == 2 and health.current.consecutive_failures == 0


def test_pipeline_cannot_accept_before_start():
    pipeline = TelemetryPipeline(DatabaseConfig("postgresql://127.0.0.1/unused"))
    with pytest.raises(RuntimeError):
        pipeline.accept(sample())


def test_postgres_unrepresentable_text_rejected_before_retry_loop():
    with pytest.raises(ValueError):
        serialize(sample(data_type=DataType.STRING, value="bad\x00text"))


RUN_A = "7c6e0000-0000-4000-8000-000000000001"
RUN_B = "7c6e0000-0000-4000-8000-000000000002"


def test_frozen_legacy_payload_preserves_original_identity_and_bytes():
    payload = (Path(__file__).parents[1] / "fixtures/legacy-telemetry-v1.json").read_bytes()
    restored = deserialize(payload)
    assert restored == sample()
    assert restored.identity_version == 1 and restored.metadata.source_run_id is None
    assert restored.event_id == "d0de3386ac35ce21bd1f5cb8d27ce9c4b8a8a22e55ee2df6a243212d9a789147"
    assert serialize(restored) == payload


@pytest.mark.parametrize("protocol", list(SourceProtocol))
def test_run_identity_distinguishes_identical_events_and_preserves_exact_replay(protocol):
    legacy = sample(source_protocol=protocol)
    a = replace(legacy, metadata=replace(legacy.metadata, source_run_id=RUN_A))
    b = replace(a, metadata=replace(a.metadata, source_run_id=RUN_B))
    assert a.event_id != b.event_id != legacy.event_id
    assert a.identity_version == b.identity_version == 2
    assert deserialize(serialize(a)) == a
    assert deserialize(serialize(a)).event_id == a.event_id
    assert serialize(a) == serialize(a)
    assert json.loads(serialize(a))["source_metadata"]["source_run_id"] == RUN_A
    assert json.loads(serialize(a))["identity_version"] == 2
    assert replace(a, sequence=999).event_id == a.event_id
    assert replace(a, metadata=replace(a.metadata, generation=2)).event_id != a.event_id
    if protocol == SourceProtocol.OPC_UA:
        assert a.event_id == "81d6ecb7763a8ae247babe6c6f648d0ec0784b3cf8b622211896e168e93bb863"
        assert replace(a, observed_timestamp=datetime.now(UTC)).event_id == a.event_id


@pytest.mark.parametrize("quality", list(EdgeQuality))
def test_v2_preserves_identity_metadata_clocks_types_and_quality(quality):
    legacy = sample(value=16.0 if quality == EdgeQuality.GOOD else None, quality=quality)
    record = replace(legacy, metadata=replace(legacy.metadata, source_run_id=RUN_A))
    restored = deserialize(serialize(record))
    assert restored == record and restored.event_id == record.event_id
    assert restored.identity_version == 2


@pytest.mark.parametrize(
    "version,run_id",
    [
        (3, RUN_A),
        (True, RUN_A),
        (1, RUN_A),
        (None, RUN_A),
        (2, None),
        (2, ""),
        (2, "not-a-uuid"),
        (2, 123),
        (2, RUN_A.upper()),
    ],
)
def test_identity_version_and_run_id_cannot_be_missing_mismatched_or_malformed(version, run_id):
    envelope = sample().to_dict()
    if version is not None:
        envelope["identity_version"] = version
    if run_id is not None:
        envelope["source_metadata"]["source_run_id"] = run_id
    with pytest.raises(ValueError):
        deserialize(json.dumps(envelope).encode())


def test_changed_run_identity_cannot_validate_an_existing_event_id():
    legacy = sample()
    record = replace(legacy, metadata=replace(legacy.metadata, source_run_id=RUN_A))
    envelope = record.to_dict()
    envelope["source_metadata"]["source_run_id"] = RUN_B
    with pytest.raises(ValueError, match="identity mismatch"):
        deserialize(json.dumps(envelope).encode())
