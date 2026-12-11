-- Explicit maintenance of an archived workstation historian. See DEPLOYMENT.md.
-- psql -v ON_ERROR_STOP=1 -v retention_days=30 -f docs/sql/telemetry_retention.sql
BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '20s';
CREATE TEMP TABLE blackstart_retention_settings(days integer CHECK(days >= 1)) ON COMMIT DROP;
INSERT INTO blackstart_retention_settings VALUES (:'retention_days'::integer);
CREATE TEMP TABLE blackstart_retired_events(event_id text PRIMARY KEY) ON COMMIT DROP;
INSERT INTO blackstart_retired_events
SELECT e.event_id
FROM blackstart.telemetry_events e
WHERE e.observed_timestamp <
        now() - make_interval(days => (SELECT days FROM blackstart_retention_settings))
    AND EXISTS (SELECT 1 FROM blackstart.mqtt_outbox o WHERE o.event_id = e.event_id)
    AND NOT EXISTS (
        SELECT 1 FROM blackstart.mqtt_outbox o
        WHERE o.event_id = e.event_id AND o.published_at IS NULL
    )
ORDER BY e.observed_timestamp, e.id
LIMIT 10000
FOR UPDATE OF e SKIP LOCKED;
DELETE FROM blackstart.mqtt_outbox o
USING blackstart_retired_events r
WHERE o.event_id = r.event_id AND o.published_at IS NOT NULL;
DELETE FROM blackstart.telemetry_events e
USING blackstart_retired_events r
WHERE e.event_id = r.event_id;
COMMIT;
