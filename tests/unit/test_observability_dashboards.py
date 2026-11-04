"""Versioned Grafana assets retain engineering meaning, clocks, quality and authority."""

import json
import re
from itertools import combinations
from pathlib import Path

import pytest

from packages.protocols.tags import TAGS, Access
from services.observability.dashboards import (
    DASHBOARD_FILES,
    PG_UID,
    PROM_UID,
    STATE_COLORS,
    STEP_HELD_TAGS,
    age_sql,
    dashboards,
    latest_sql,
    query_targets,
    state_sql,
    trend_sql,
    write_dashboards,
)

ROOT = Path(__file__).resolve().parents[2]


def test_provisioned_json_is_reproducible_and_all_dashboards_have_stable_identity(tmp_path):
    write_dashboards(tmp_path)
    documents = dashboards()
    assert set(documents) == {
        "blackstart-plant", "blackstart-controls", "blackstart-history", "blackstart-health"
    }
    for uid, document in documents.items():
        checked_in = ROOT / "observability/grafana/dashboards" / DASHBOARD_FILES[uid]
        assert checked_in.read_bytes() == (tmp_path / DASHBOARD_FILES[uid]).read_bytes()
        assert json.loads(checked_in.read_text()) == document
        assert document["uid"] == uid
        assert document["title"].startswith("BlackStart / ")
        assert document["editable"] is False and document["timezone"] == "utc"
        assert "simulated-plant" in document["tags"]
        assert document["links"] and document["panels"]


def test_panels_have_readable_nonoverlapping_grid_and_only_builtin_readonly_visualizations():
    allowed = {"stat", "timeseries", "state-timeline", "table", "text"}
    for document in dashboards().values():
        identities = [panel["id"] for panel in document["panels"]]
        assert len(identities) == len(set(identities))
        for panel in document["panels"]:
            assert panel["type"] in allowed
            assert not panel.get("actions")
            grid = panel["gridPos"]
            assert grid["x"] >= 0 and grid["y"] >= 0
            assert 0 < grid["w"] <= 24 and grid["h"] >= 3
            assert grid["x"] + grid["w"] <= 24
            if panel["type"] == "text":
                assert panel["options"]["mode"] == "markdown"
                assert "<script" not in panel["options"]["content"]
        for first, second in combinations(document["panels"], 2):
            a, b = first["gridPos"], second["gridPos"]
            assert (a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
                    or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"])


def test_process_queries_use_only_real_readonly_tags_and_observed_utc():
    names = set()
    for _uid, _panel_id, target in query_targets():
        assert target["datasource"]["uid"] in {PG_UID, PROM_UID}
        if "rawSql" not in target:
            continue
        sql = target["rawSql"]
        assert sql.startswith("SELECT ")
        assert "blackstart.telemetry_events" in sql
        assert "source_timestamp" not in sql
        assert "mqtt_outbox" not in sql and "convert_from" not in sql
        assert not re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE)\b", sql)
        names.update(re.findall(r"'((?:plant|pump|chiller|control|alarm|permissive|interlock|system)"
                                r"\.[a-z0-9_.]+)'", sql))
    assert names
    assert names <= {name for name, tag in TAGS.items() if tag.access == Access.READ_ONLY}
    assert {
        "plant.chws.temperature", "plant.chwr.temperature", "plant.heat_load",
        "control.chws.applied_setpoint", "control.chws.process_variable", "control.chws.error",
        "control.chws.output", "control.chws.p_term", "control.chws.i_term", "control.chws.d_term",
        "pump.p101.command", "pump.p101.flow", "pump.p101.head",
        "pump.p101.differential_pressure", "pump.p101.state", "pump.p101.owner",
        "chiller.ch01.command", "chiller.ch01.actual_cooling", "chiller.ch01.requested_cooling",
        "chiller.ch01.leaving_temperature", "chiller.ch01.state", "chiller.ch01.owner",
        "control.chws.mode", "permissive.chiller.pump_running", "permissive.chiller.minimum_flow",
        "permissive.chiller.no_hard_trip", "interlock.chiller.loss_of_flow",
        "interlock.chiller.pump_unavailable", "alarm.chws_high", "alarm.chws_low",
        "alarm.loss_of_flow", "alarm.chiller_tripped", "system.simulation_time",
    } <= names


def test_latest_value_and_age_queries_do_not_hide_bad_observations_or_stable_ua_values():
    for sql in (latest_sql("plant.chws.temperature", "CHWS"), age_sql("plant.chws.temperature")):
        assert "ORDER BY observed_timestamp DESC, id DESC LIMIT 1" in sql
        assert "observed_timestamp <= $__timeTo()" in sql
        assert "$__timeFilter" not in sql  # Stable latest values may precede range start.
        assert "AND quality" not in sql and "WHERE quality" not in sql
    sql = latest_sql("plant.chws.temperature", "CHWS")
    assert "CASE WHEN quality = 'GOOD' THEN value_double ELSE NULL END" in sql
    assert "COALESCE" not in sql and "ELSE 0" not in sql
    assert "clock_timestamp() - observed_timestamp" in age_sql("plant.chws.temperature")


def test_trends_preserve_explicit_failure_gaps_and_bound_display_resolution():
    sql = trend_sql("pump.p101.flow", "Flow")
    assert "$__timeFilter(observed_timestamp)" in sql
    assert "$__timeGroupAlias(observed_timestamp, '$__interval')" in sql
    assert "CASE WHEN bool_and(quality = 'GOOD') THEN avg(value_double) ELSE NULL END" in sql
    assert "AND quality" not in sql and "ELSE 0" not in sql
    for document in dashboards().values():
        for panel in document["panels"]:
            if panel["type"] in {"timeseries", "state-timeline"}:
                assert panel["fieldConfig"]["defaults"]["custom"]["spanNulls"] is False


@pytest.mark.parametrize("kind,true_text,false_text", [
    ("permissive", "SATISFIED", "NOT SATISFIED"),
    ("interlock", "ACTIVE", "INACTIVE"),
    ("alarm", "ACTIVE", "INACTIVE"),
    ("trip", "TRIPPED", "CLEAR"),
])
def test_true_false_mapping_preserves_safety_meaning(kind, true_text, false_text):
    sql = latest_sql("alarm.chiller_tripped", "State", kind=kind)
    assert f"WHEN value_boolean THEN '{true_text}' ELSE '{false_text}' END" in sql
    assert "quality <> 'GOOD' OR value_boolean IS NULL THEN 'UNKNOWN'" in sql
    assert STATE_COLORS["SATISFIED"] == STATE_COLORS["INACTIVE"] == "green"
    assert STATE_COLORS["NOT SATISFIED"] == STATE_COLORS["ACTIVE"] == "red"
    assert STATE_COLORS["UNKNOWN"] not in {"red", "green"}


def test_controls_units_distinguish_temperature_error_and_percent_contributions():
    panels = {p["title"]: p for p in dashboards()["blackstart-controls"]["panels"]}
    pid_temperature = panels["PID process variable and applied setpoint"]
    assert pid_temperature["fieldConfig"]["defaults"]["unit"] == "celsius"
    assert panels["Control error · PV minus SP"]["fieldConfig"]["defaults"]["unit"] == "suffix:K"
    assert panels["PID contributions"]["fieldConfig"]["defaults"]["unit"] == "percent"
    assert panels["Mode, ownership and equipment sequencing"]["type"] == "state-timeline"
    comparison = panels["PID output versus final chiller command"]["targets"]
    assert len(comparison) == 2
    assert "'control.chws.output'" in comparison[0]["rawSql"]
    assert "'chiller.ch01.command'" in comparison[1]["rawSql"]


def test_protocol_comparison_keeps_provenance_and_queries_never_reconcile_observations():
    panels = {p["title"]: p for p in dashboards()["blackstart-history"]["panels"]}
    comparison = panels["Independent protocol observations · P-101 flow"]
    first, second = comparison["targets"]
    assert "source_protocol = 'OPC_UA'" in first["rawSql"]
    assert "source_protocol = 'MODBUS_TCP'" in second["rawSql"]
    assert "No exact synchronization" in comparison["description"]


def test_datasources_and_dashboards_are_file_provisioned_without_embedded_credentials():
    directory = ROOT / "observability/grafana/provisioning"
    datasource = (directory / "datasources/blackstart.yaml").read_text()
    provider = (directory / "dashboards/blackstart.yaml").read_text()
    assert "uid: blackstart-postgres" in datasource and "uid: blackstart-prometheus" in datasource
    assert "password: $PGPASSWORD" in datasource and "user: $PGUSER" in datasource
    assert datasource.count("editable: false") == 2
    assert "type: grafana-postgresql-datasource" in datasource
    assert "allowUiUpdates: false" in provider
    assert "path: $BLACKSTART_DASHBOARD_PATH" in provider


def test_steady_settings_are_step_held_without_filling_bad_observations_or_temperatures():
    for name in STEP_HELD_TAGS:
        sql = trend_sql(name, "Setting")
        assert "CAST($__timeFrom() AS timestamptz)" in sql
        assert "CAST($__timeTo() AS timestamptz)" in sql
        assert "quality = 'GOOD' THEN value_double ELSE NULL" in sql
        assert "CASE WHEN bool_and(quality = 'GOOD') THEN" in sql
        assert "observed_timestamp < $__timeFrom()" in sql
        assert "ORDER BY observed_timestamp DESC, id DESC LIMIT 1" in sql
        assert "AND quality" not in sql
    assert "UNION ALL" not in trend_sql("plant.chws.temperature", "CHWS")
    overview = dashboards()["blackstart-plant"]
    trend = next(p for p in overview["panels"] if p["title"] == "CHWS / CHWR and applied setpoint")
    assert "visualization inference" in trend["description"]
    overrides = trend["fieldConfig"]["overrides"]
    assert overrides == [{
        "matcher": {"id": "byName", "options": "Applied setpoint"},
        "properties": [{"id": "custom.lineInterpolation", "value": "stepAfter"}],
    }]


def test_steady_categorical_states_have_an_asof_boundary_seed_instead_of_empty_timelines():
    sql = state_sql("control.chws.mode", "Applied mode")
    assert "CAST($__timeFrom() AS timestamptz)" in sql
    assert "observed_timestamp < $__timeFrom()" in sql
    assert "UNION ALL" in sql
    assert "ELSE 'UNKNOWN'" in sql
    assert "ORDER BY observed_timestamp DESC, id DESC LIMIT 1" in sql
    assert "AND quality" not in sql


def test_process_lifecycle_panels_select_telemetry_instead_of_the_monitoring_process():
    # Both supplied scrape jobs export process_start_time_seconds. Lifecycle
    # panels must restrict that shared metric to the process whose health they show.
    panels = {p["title"]: p for p in dashboards()["blackstart-health"]["panels"]}
    for title in ("Process uptime", "Process restarts in visible range"):
        targets = panels[title]["targets"]
        assert len(targets) == 1
        expression = targets[0]["expr"]
        selectors = re.findall(r"process_start_time_seconds(\{[^}]*\})?", expression)
        assert selectors == ['{job="blackstart-telemetry"}']
        assert targets[0]["instant"] is True


def test_sql_stat_cards_include_text_fields_in_the_display_reducer():
    for document in dashboards().values():
        for panel in document["panels"]:
            if panel["type"] != "stat":
                continue
            sql = panel["targets"][0].get("rawSql", "")
            if "value_text" in sql or "value_boolean" in sql:
                assert panel["options"]["reduceOptions"]["fields"] == "/.*/"
