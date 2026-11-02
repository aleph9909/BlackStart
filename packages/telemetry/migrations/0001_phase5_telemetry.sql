CREATE TABLE telemetry_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE CHECK (event_id ~ '^[0-9a-f]{64}$'),
    schema_version INTEGER NOT NULL CHECK (schema_version = 1),
    canonical_name TEXT NOT NULL,
    data_type TEXT NOT NULL CHECK (data_type IN ('Double', 'Boolean', 'String')),
    value_double DOUBLE PRECISION,
    value_boolean BOOLEAN,
    value_text TEXT,
    engineering_unit TEXT NOT NULL,
    classification TEXT NOT NULL,
    quality TEXT NOT NULL CHECK (quality IN (
        'GOOD', 'UNCERTAIN', 'BAD', 'UNAVAILABLE', 'COMMUNICATION_ERROR', 'DEVICE_ERROR'
    )),
    source_protocol TEXT NOT NULL CHECK (source_protocol IN ('OPC_UA', 'MODBUS_TCP')),
    source_endpoint TEXT NOT NULL,
    source_timestamp TIMESTAMPTZ,
    observed_timestamp TIMESTAMPTZ NOT NULL,
    source_generation BIGINT NOT NULL CHECK (source_generation >= 0),
    source_address TEXT NOT NULL,
    source_clock TEXT NOT NULL CHECK (source_clock IN ('simulation_epoch_2000_utc', 'not_provided')),
    raw_status BIGINT CHECK (raw_status BETWEEN 0 AND 4294967295),
    server_timestamp TIMESTAMPTZ,
    source_error TEXT,
    edge_sequence BIGINT NOT NULL CHECK (edge_sequence >= 0),
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK (
        (value_double IS NULL AND value_boolean IS NULL AND value_text IS NULL AND quality <> 'GOOD')
        OR (data_type = 'Double' AND value_double IS NOT NULL
            AND value_double > '-Infinity'::DOUBLE PRECISION
            AND value_double < 'Infinity'::DOUBLE PRECISION
            AND value_boolean IS NULL AND value_text IS NULL)
        OR (data_type = 'Boolean' AND value_boolean IS NOT NULL
            AND value_double IS NULL AND value_text IS NULL)
        OR (data_type = 'String' AND value_text IS NOT NULL
            AND value_double IS NULL AND value_boolean IS NULL)
    )
);

CREATE INDEX telemetry_tag_observed ON telemetry_events (canonical_name, observed_timestamp, id);
CREATE INDEX telemetry_source_observed ON telemetry_events (source_protocol, observed_timestamp, id);
CREATE INDEX telemetry_alarm_observed ON telemetry_events (observed_timestamp, id)
    WHERE canonical_name LIKE 'alarm.%';

CREATE TABLE mqtt_outbox (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES telemetry_events(event_id),
    topic TEXT NOT NULL CHECK (topic LIKE 'blackstart/v1/telemetry/%' AND topic !~ '[+#]'),
    payload BYTEA NOT NULL CHECK (octet_length(payload) > 0),
    qos SMALLINT NOT NULL DEFAULT 1 CHECK (qos = 1),
    retain BOOLEAN NOT NULL DEFAULT FALSE CHECK (NOT retain),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    published_at TIMESTAMPTZ,
    attempt_count BIGINT NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_error TEXT,
    UNIQUE (event_id, topic)
);

CREATE INDEX mqtt_outbox_pending ON mqtt_outbox (id) WHERE published_at IS NULL;
