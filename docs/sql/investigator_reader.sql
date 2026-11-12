-- Run as the historian administrator after Phase 5 initialization.
-- Provision a fresh login named blackstart_investigator before running this script.
BEGIN;
CREATE OR REPLACE VIEW blackstart.investigator_observations WITH (security_barrier = true) AS
SELECT e.id, e.event_id, e.canonical_name, e.data_type, e.value_double, e.value_boolean,
       e.value_text, e.engineering_unit, e.classification, e.quality, e.source_protocol,
       e.source_endpoint, e.source_timestamp, e.observed_timestamp, e.source_generation,
       e.source_clock, e.ingested_at, o.published_at AS mqtt_marked_published_at,
       convert_from(o.payload, 'UTF8')::jsonb #>> '{source_metadata,source_run_id}' AS source_run_id
FROM blackstart.telemetry_events AS e
LEFT JOIN LATERAL (
    SELECT payload, published_at
    FROM blackstart.mqtt_outbox AS m
    WHERE m.event_id = e.event_id
    ORDER BY m.id
    LIMIT 1
) AS o ON true;
REVOKE ALL ON blackstart.investigator_observations FROM PUBLIC;
ALTER ROLE blackstart_investigator
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
ALTER ROLE blackstart_investigator SET default_transaction_read_only = on;
REVOKE ALL ON SCHEMA blackstart FROM blackstart_investigator;
REVOKE ALL ON ALL TABLES IN SCHEMA blackstart FROM blackstart_investigator;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA blackstart FROM blackstart_investigator;
GRANT USAGE ON SCHEMA blackstart TO blackstart_investigator;
GRANT SELECT ON blackstart.investigator_observations TO blackstart_investigator;
DO $$
DECLARE
    reader oid := 'blackstart_investigator'::regrole;
BEGIN
    IF EXISTS (SELECT 1 FROM pg_auth_members WHERE member = reader) OR EXISTS (
        SELECT 1 FROM pg_shdepend WHERE refclassid = 'pg_authid'::regclass
            AND refobjid = reader AND deptype = 'o'
    ) OR has_database_privilege(reader, current_database(), 'CREATE,TEMPORARY') OR EXISTS (
        SELECT 1 FROM pg_namespace WHERE has_schema_privilege(reader, oid, 'CREATE')
    ) OR has_table_privilege(reader, 'blackstart.telemetry_events',
        'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') OR
        has_table_privilege(reader, 'blackstart.mqtt_outbox',
        'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') OR
        has_table_privilege(reader, 'blackstart.investigator_observations',
        'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
    THEN
        RAISE EXCEPTION 'investigator must use a dedicated view-only historian login';
    END IF;
END $$;
COMMIT;
