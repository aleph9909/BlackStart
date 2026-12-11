#!/usr/bin/env bash
# Run only against the disposable project created by CI.
set -euo pipefail

python_for_test=${BLACKSTART_TEST_PYTHON:-python}
export BLACKSTART_UI_PORT=${BLACKSTART_UI_PORT:-8080}
url="http://127.0.0.1:$BLACKSTART_UI_PORT"
curl -fsS "$url/api/ready"
"$python_for_test" tests/e2e/operator_browser.py --url "$url"
curl -fsS "$url/api/jobs?kind=twin" > artifacts/operator-browser/before-restart.json
original_event=$(docker compose exec -T postgres psql -U blackstart -d blackstart -Atc   'SELECT event_id FROM blackstart.telemetry_events ORDER BY id LIMIT 1')
original_run=$(curl -fsS "$url/api/live" | "$python_for_test" -c 'import json,sys;print(json.load(sys.stdin)["run_id"])')
[[ -n "$original_event" ]] && [[ -n "$original_run" ]]

# With the plant off the original observation remains visible as stale, then a
# restarted process has a new simulation identity. Other state volumes persist.
docker compose stop plant
for attempt in {1..15}; do
  if curl -fsS "$url/api/live" | "$python_for_test" -c 'import sys,json; assert json.load(sys.stdin)["connection"] == "stale"' 2>/dev/null; then
    break
  fi
  if [[ "$attempt" = 15 ]]; then exit 1; fi
  sleep 1
done
docker compose start plant
docker compose restart web postgres
for attempt in {1..30}; do
  if curl -fsS "$url/api/ready" >/dev/null 2>&1 && curl -fsS \
    "$url/api/history?tag=plant.chws.temperature" | "$python_for_test" \
    -c 'import sys,json; assert json.load(sys.stdin)["observations"]' 2>/dev/null; then
    break
  fi
  if [[ "$attempt" = 30 ]]; then exit 1; fi
  sleep 1
done
curl -fsS "$url/api/jobs?kind=twin" > artifacts/operator-browser/after-restart.json
cmp artifacts/operator-browser/{before,after}-restart.json
current_event=$(docker compose exec -T postgres psql -U blackstart -d blackstart -Atc   'SELECT event_id FROM blackstart.telemetry_events ORDER BY id LIMIT 1')
current_run=$(curl -fsS "$url/api/live" | "$python_for_test" -c 'import json,sys;print(json.load(sys.stdin)["run_id"])')
[[ "$original_event" = "$current_event" ]]
[[ "$original_run" != "$current_run" ]]

docker compose exec -T postgres psql -U blackstart -d blackstart -v ON_ERROR_STOP=1 <<'SQL'
SET ROLE blackstart_investigator;
SET default_transaction_read_only = off;
SELECT count(*) FROM blackstart.investigator_observations;
DO $$
BEGIN
  IF has_table_privilege(current_user, 'blackstart.mqtt_outbox', 'SELECT,UPDATE')
     OR has_table_privilege(current_user, 'blackstart.telemetry_events', 'UPDATE')
  THEN RAISE EXCEPTION 'reader exceeded historian view privileges';
  END IF;
END $$;
SQL
