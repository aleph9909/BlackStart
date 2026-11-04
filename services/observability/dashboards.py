"""Deterministic, read-only Grafana dashboards over Phase 5 history and service metrics.

Run ``python -m services.observability.dashboards`` after changing the builder. Grafana
owns macro expansion; observed UTC is the time dimension, never UA simulation epoch.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

PG_UID = "blackstart-postgres"
PROM_UID = "blackstart-prometheus"
PG = {"type": "grafana-postgresql-datasource", "uid": PG_UID}
PROM = {"type": "prometheus", "uid": PROM_UID}
TABLE = "blackstart.telemetry_events"
GRAFANA_VERSION = "13.3.0"
DASHBOARD_FILES = {
    "blackstart-plant": "plant-overview.json",
    "blackstart-controls": "controls-safety.json",
    "blackstart-history": "equipment-history.json",
    "blackstart-health": "edge-pipeline-health.json",
}
TITLES = {
    "blackstart-plant": "BlackStart / Plant Overview",
    "blackstart-controls": "BlackStart / Controls & Safety",
    "blackstart-history": "BlackStart / Equipment & Process History",
    "blackstart-health": "BlackStart / Edge & Pipeline Health",
}
STATE_COLORS = {
    "OFF": "dark-gray",
    "STARTING": "blue",
    "RUNNING": "green",
    "STOPPING": "yellow",
    "FAULTED": "red",
    "AUTO": "blue",
    "MANUAL": "orange",
    "SEQUENCE": "purple",
    "INTERLOCK": "red",
    "UNKNOWN": "dark-gray",
    "SATISFIED": "green",
    "NOT SATISFIED": "red",
    "ACTIVE": "red",
    "INACTIVE": "green",
    "TRIPPED": "red",
    "CLEAR": "green",
    "GOOD": "green",
    "UNCERTAIN": "yellow",
    "BAD": "red",
    "UNAVAILABLE": "dark-gray",
    "COMMUNICATION_ERROR": "orange",
    "DEVICE_ERROR": "red",
}
STEP_HELD_TAGS = frozenset({
    "control.chws.applied_setpoint", "pump.p101.command", "chiller.ch01.command",
    "plant.heat_load", "chiller.ch01.requested_cooling",
})
AXIS_LABELS = {
    "celsius": "Temperature (°C)", "percent": "Command / contribution (%)",
    "suffix:K": "Temperature difference (K)", "suffix:kg/s": "Mass flow (kg/s)",
    "suffix:kW": "Thermal power (kW)", "lengthm": "Head (m)",
    "pressurekpa": "Differential pressure (kPa)", "s": "Seconds",
}


def _literal(value: str) -> str:
    """Only builder-owned names/labels enter SQL; escaping also keeps labels explicit."""
    return "'" + value.replace("'", "''") + "'"


def _alias(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def latest_sql(name: str, label: str, *, kind: str = "number") -> str:
    """Newest observation at the selected end, including bad observations, not last GOOD.

    No lower bound: an unchanged UA value may predate the visible trend range. Signal
    age and independently scraped session health provide the context for that value.
    """
    if kind == "number":
        value = "CASE WHEN quality = 'GOOD' THEN value_double ELSE NULL END"
    elif kind == "state":
        value = "CASE WHEN quality = 'GOOD' THEN value_text ELSE 'UNKNOWN' END"
    else:
        true, false = {
            "permissive": ("SATISFIED", "NOT SATISFIED"),
            "interlock": ("ACTIVE", "INACTIVE"),
            "alarm": ("ACTIVE", "INACTIVE"),
            "trip": ("TRIPPED", "CLEAR"),
        }[kind]
        value = (
            "CASE WHEN quality <> 'GOOD' OR value_boolean IS NULL THEN 'UNKNOWN' "
            f"WHEN value_boolean THEN {_literal(true)} ELSE {_literal(false)} END"
        )
    return (
        f"SELECT {value} AS {_alias(label)}\nFROM {TABLE}\n"
        f"WHERE canonical_name = {_literal(name)} AND source_protocol = 'OPC_UA'\n"
        "  AND observed_timestamp <= $__timeTo()\n"
        "ORDER BY observed_timestamp DESC, id DESC LIMIT 1"
    )


def trend_sql(name: str, label: str, *, protocol: str = "OPC_UA") -> str:
    """Bucket only GOOD numeric values; any failed observation makes that bucket a gap."""
    if name in STEP_HELD_TAGS:
        return _held_numeric_sql(name, label, protocol)
    return (
        "SELECT $__timeGroupAlias(observed_timestamp, '$__interval'),\n"
        f"  CASE WHEN bool_and(quality = 'GOOD') THEN avg(value_double) ELSE NULL END "
        f"AS {_alias(label)}\nFROM {TABLE}\n"
        f"WHERE canonical_name = {_literal(name)} AND source_protocol = {_literal(protocol)}\n"
        "  AND $__timeFilter(observed_timestamp)\nGROUP BY 1 ORDER BY 1"
    )


def _held_numeric_sql(name: str, label: str, protocol: str) -> str:
    """Display settings as held samples, not as newly acquired or persisted observations."""
    point = f"canonical_name = {_literal(name)} AND source_protocol = {_literal(protocol)}"
    value = "CASE WHEN quality = 'GOOD' THEN value_double ELSE NULL END"
    return (
        f'SELECT "time", {_alias(label)} FROM (\n'
        f"  SELECT CAST($__timeFrom() AS timestamptz) AS \"time\", {value} "
        f"AS {_alias(label)}, 0 AS boundary_order\n"
        f"  FROM (SELECT quality, value_double FROM {TABLE} WHERE {point}\n"
        "    AND observed_timestamp < $__timeFrom()\n"
        "    ORDER BY observed_timestamp DESC, id DESC LIMIT 1) prior\n"
        "  UNION ALL\n"
        "  SELECT max(observed_timestamp) AS \"time\",\n"
        "    CASE WHEN bool_and(quality = 'GOOD') THEN\n"
        "      (array_agg(value_double ORDER BY observed_timestamp DESC, id DESC))[1]\n"
        f"    ELSE NULL END AS {_alias(label)}, 1 AS boundary_order\n"
        f"  FROM {TABLE} WHERE {point} AND $__timeFilter(observed_timestamp)\n"
        "  GROUP BY $__timeGroup(observed_timestamp, '$__interval')\n"
        "  UNION ALL\n"
        f"  SELECT CAST($__timeTo() AS timestamptz) AS \"time\", {value} "
        f"AS {_alias(label)}, 2 AS boundary_order\n"
        f"  FROM (SELECT quality, value_double FROM {TABLE} WHERE {point}\n"
        "    AND observed_timestamp <= $__timeTo()\n"
        "    ORDER BY observed_timestamp DESC, id DESC LIMIT 1) latest\n"
        ') history ORDER BY "time", boundary_order'
    )


def state_sql(name: str, label: str, *, kind: str = "state") -> str:
    if kind == "state":
        value = "CASE WHEN quality = 'GOOD' THEN value_text ELSE 'UNKNOWN' END"
    else:
        true, false = (
            ("SATISFIED", "NOT SATISFIED") if kind == "permissive" else ("ACTIVE", "INACTIVE")
        )
        value = (
            "CASE WHEN quality <> 'GOOD' OR value_boolean IS NULL THEN 'UNKNOWN' "
            f"WHEN value_boolean THEN {_literal(true)} ELSE {_literal(false)} END"
        )
    point = f"canonical_name = {_literal(name)} AND source_protocol = 'OPC_UA'"
    return (
        f'SELECT "time", {_alias(label)} FROM (\n'
        f"  SELECT CAST($__timeFrom() AS timestamptz) AS \"time\", {value} "
        f"AS {_alias(label)}, 0 AS boundary_order, id\n"
        f"  FROM (SELECT * FROM {TABLE} WHERE {point}\n"
        "    AND observed_timestamp < $__timeFrom()\n"
        "    ORDER BY observed_timestamp DESC, id DESC LIMIT 1) prior\n"
        "  UNION ALL\n"
        f"  SELECT observed_timestamp AS \"time\", {value} AS {_alias(label)}, "
        f"1 AS boundary_order, id FROM {TABLE}\n"
        f"  WHERE {point} AND $__timeFilter(observed_timestamp)\n"
        ') history ORDER BY "time", boundary_order, id'
    )


def age_sql(name: str) -> str:
    return (
        'SELECT extract(epoch FROM (clock_timestamp() - observed_timestamp)) AS "Age"\n'
        f"FROM {TABLE}\nWHERE canonical_name = {_literal(name)} "
        "AND source_protocol = 'OPC_UA'\n"
        "  AND observed_timestamp <= $__timeTo()\n"
        "ORDER BY observed_timestamp DESC, id DESC LIMIT 1"
    )


def _sql(query: str, *, table: bool = False) -> dict[str, object]:
    return {
        "refId": "A",
        "datasource": PG,
        "rawSql": query,
        "format": "table" if table else "time_series",
        "editorMode": "code",
        "rawQuery": True,
    }


def _prom(expr: str, label: str, *, instant: bool = False) -> dict[str, object]:
    return {
        "refId": "A",
        "datasource": PROM,
        "expr": expr,
        "legendFormat": label,
        "instant": instant,
        "range": not instant,
        "editorMode": "code",
    }


def _mappings() -> list[dict[str, object]]:
    return [
        {
            "type": "value",
            "options": {
                value: {"text": value, "color": color, "index": i}
                for i, (value, color) in enumerate(STATE_COLORS.items())
            },
        }
    ]


def _up_mappings() -> list[dict[str, object]]:
    return [
        {
            "type": "value",
            "options": {
                "0": {"text": "DOWN", "color": "red", "index": 0},
                "1": {"text": "HEALTHY", "color": "green", "index": 1},
            },
        }
    ]


def _unavailable_mapping() -> dict[str, object]:
    return {
        "type": "special", "options": {
            "match": "null+nan",
            "result": {"text": "UNAVAILABLE", "color": "dark-gray", "index": 0},
        },
    }


@dataclass
class _Dashboard:
    uid: str
    panels: list[dict[str, object]] = field(default_factory=list)
    queries: list[tuple[str, int, dict[str, object]]] = field(default_factory=list)

    def panel(
        self,
        title: str,
        kind: str,
        grid: tuple[int, int, int, int],
        targets: list[dict[str, object]] | None = None,
        *,
        unit: str = "none",
        description: str = "",
        options: dict[str, object] | None = None,
        defaults: dict[str, object] | None = None,
        overrides: list[dict[str, object]] | None = None,
    ) -> None:
        x, y, width, height = grid
        identity = len(self.panels) + 1
        queries = []
        for i, target in enumerate(targets or []):
            query = {**target, "refId": chr(65 + i)}
            queries.append(query)
            self.queries.append((self.uid, identity, query))
        field_defaults: dict[str, object] = {
            "unit": unit,
            "noValue": "UNAVAILABLE",
            "decimals": 2,
            "color": {"mode": "palette-classic"},
            **(defaults or {}),
        }
        self.panels.append(
            {
                "id": identity,
                "title": title,
                "type": kind,
                "gridPos": {"x": x, "y": y, "w": width, "h": height},
                "description": description,
                "transparent": False,
                "pluginVersion": GRAFANA_VERSION,
                "targets": queries,
                "fieldConfig": {
                    "defaults": field_defaults,
                    "overrides": overrides or [],
                },
                "options": options or {},
            }
        )

    def text(self, title: str, body: str, grid: tuple[int, int, int, int]) -> None:
        self.panel(title, "text", grid, options={"mode": "markdown", "content": body})

    def stat(
        self,
        title: str,
        name: str,
        grid: tuple[int, int, int, int],
        *,
        unit: str = "none",
        kind: str = "number",
        color: str = "blue",
        description: str = "",
    ) -> None:
        self.panel(
            title,
            "stat",
            grid,
            [_sql(latest_sql(name, title, kind=kind), table=True)],
            unit=unit,
            description=description or (
                "Latest OPC UA observation at or before the selected end time. A bad latest "
                "observation is unavailable, never replaced with an older GOOD value. "
                "An old unchanged tag can coexist with a healthy subscription; see signal age."
            ),
            options={
                "reduceOptions": {"calcs": ["last"], "fields": "/.*/", "values": False},
                "colorMode": "value",
                "graphMode": "none",
                "justifyMode": "auto",
                "textMode": "value",
                "orientation": "auto",
                "wideLayout": True,
            },
            defaults={
                "color": {"mode": "fixed", "fixedColor": color},
                "mappings": (_mappings() if kind != "number" else []) + [_unavailable_mapping()],
            },
        )

    def health_stat(
        self,
        title: str,
        expr: str,
        grid: tuple[int, int, int, int],
        *,
        unit: str = "none",
        up: bool = False,
        description: str = "",
    ) -> None:
        self.panel(
            title,
            "stat",
            grid,
            [_prom(expr, title, instant=True)],
            unit=unit,
            description=description,
            options={
                "reduceOptions": {"calcs": ["last"], "fields": "", "values": False},
                "colorMode": "value",
                "graphMode": "none",
                "textMode": "value",
                "orientation": "auto",
                "wideLayout": True,
            },
            defaults={
                "color": {"mode": "fixed", "fixedColor": "blue"},
                "mappings": (_up_mappings() if up else []) + [_unavailable_mapping()],
            },
        )

    def trend(
        self,
        title: str,
        series: list[tuple[str, str]],
        grid: tuple[int, int, int, int],
        *,
        unit: str,
        description: str = "",
        protocols: list[str] | None = None,
    ) -> None:
        held_labels = [label for name, label in series if name in STEP_HELD_TAGS]
        meaning = (
            " Settings/commands (" + ", ".join(held_labels) + ") use explicitly step-held "
            "presentation between observations, with as-of-range boundary values. Display "
            "buckets retain the last setting only when all observations are GOOD. This is "
            "a visualization inference, not new measurements or persisted events; actual "
            "bad observations break the held line. Temperatures are never held."
        ) if held_labels else ""
        self.panel(
            title,
            "timeseries",
            grid,
            [
                _sql(trend_sql(name, label, protocol=(protocols or ["OPC_UA"] * len(series))[i]))
                for i, (name, label) in enumerate(series)
            ],
            unit=unit,
            description=(description or (
                "Observed UTC; source timestamps remain in their native clock domain. "
                "GOOD values are averaged within display buckets. A bucket containing a "
                "bad/unavailable observation is null. Failed readings are never zero; "
                "lines do not bridge explicit null buckets."
            )) + meaning,
            options={
                "legend": {"displayMode": "list", "placement": "bottom", "calcs": ["last"]},
                "tooltip": {"mode": "multi", "sort": "none"},
            },
            defaults={
                "custom": {
                    "drawStyle": "line",
                    "lineInterpolation": "linear",
                    "lineWidth": 2,
                    "fillOpacity": 4,
                    "showPoints": "auto",
                    "spanNulls": False,
                    "insertNulls": False,
                    "axisPlacement": "auto",
                    "axisLabel": AXIS_LABELS.get(unit, ""),
                    **({"axisSoftMin": 4, "axisSoftMax": 16} if unit == "celsius" else {}),
                }
            },
            overrides=[{
                "matcher": {"id": "byName", "options": label},
                "properties": [{"id": "custom.lineInterpolation", "value": "stepAfter"}],
            } for label in held_labels],
        )

    def timeline(
        self,
        title: str,
        series: list[tuple[str, str]],
        grid: tuple[int, int, int, int],
        *,
        kind: str = "state",
    ) -> None:
        self.panel(
            title,
            "state-timeline",
            grid,
            [_sql(state_sql(name, label, kind=kind), table=True) for name, label in series],
            description=(
                "Observed states from PostgreSQL. The latest state before the selected range "
                "is carried to its start as an explicitly displayed as-of state, not a new "
                "persisted event or transition. Session health and signal age remain separate. "
                "Bad observations become UNKNOWN. True permissives mean SATISFIED; true "
                "interlocks and alarms mean ACTIVE. No alarm acknowledgment is implemented."
            ),
            options={
                "mergeValues": True,
                "showValue": "auto",
                "alignValue": "left",
                "rowHeight": 0.8,
                "legend": {"showLegend": True, "displayMode": "list"},
                "tooltip": {"mode": "single", "sort": "none"},
            },
            defaults={
                "mappings": _mappings(),
                "color": {"mode": "thresholds"},
                "custom": {"lineWidth": 0, "fillOpacity": 80, "spanNulls": False},
            },
        )

    def prom_trend(
        self,
        title: str,
        series: list[tuple[str, str]],
        grid: tuple[int, int, int, int],
        *,
        unit: str = "short",
        description: str = "",
    ) -> None:
        self.panel(
            title,
            "timeseries",
            grid,
            [_prom(expr, label) for expr, label in series],
            unit=unit,
            description=description,
            options={
                "legend": {"displayMode": "list", "placement": "bottom", "calcs": ["last"]},
                "tooltip": {"mode": "multi", "sort": "none"},
            },
            defaults={
                "custom": {
                    "drawStyle": "line",
                    "lineWidth": 2,
                    "fillOpacity": 6,
                    "showPoints": "never",
                    "spanNulls": False,
                    "axisPlacement": "auto",
                }
            },
        )

    def document(self) -> dict[str, object]:
        return {
            "id": None,
            "uid": self.uid,
            "title": TITLES[self.uid],
            "description": (
                "Simulated chilled-water laboratory. Read-only engineering observations. "
                "Process history: PostgreSQL observed UTC; service health: Prometheus."
            ),
            "schemaVersion": 41,
            "version": 1,
            "editable": False,
            "graphTooltip": 1,
            "style": "dark",
            "timezone": "utc",
            "refresh": "5s",
            "time": {"from": "now-15m", "to": "now"},
            "timepicker": {"refresh_intervals": ["5s", "10s", "30s", "1m"]},
            "tags": ["blackstart", "phase-6", "simulated-plant", "read-only"],
            "links": [
                {
                    "title": title.removeprefix("BlackStart / "),
                    "type": "link",
                    "url": f"/d/{uid}",
                    "keepTime": True,
                    "includeVars": False,
                    "targetBlank": False,
                }
                for uid, title in TITLES.items()
            ],
            "templating": {"list": []},
            "annotations": {"list": []},
            "panels": self.panels,
        }


def _latest_quality_sql() -> str:
    points = [
        ("plant.chws.temperature", "OPC_UA"), ("plant.chwr.temperature", "OPC_UA"),
        ("control.chws.applied_setpoint", "OPC_UA"), ("pump.p101.flow", "OPC_UA"),
        ("pump.p101.flow", "MODBUS_TCP"), ("chiller.ch01.actual_cooling", "OPC_UA"),
        ("chiller.ch01.state", "OPC_UA"),
    ]
    rows = ", ".join(f"({_literal(name)}, {_literal(protocol)})" for name, protocol in points)
    return (
        'SELECT points.name AS "Signal", points.protocol AS "Source", '
        "COALESCE(latest.quality, 'NO OBSERVATION') AS \"Quality\", "
        'latest.observed_timestamp AS "Last observed UTC",\n'
        '  extract(epoch FROM (clock_timestamp() - latest.observed_timestamp)) '
        'AS "Signal age (s)"\n'
        f"FROM (VALUES {rows}) AS points(name, protocol)\n"
        "LEFT JOIN LATERAL (\n"
        f"  SELECT quality, observed_timestamp FROM {TABLE}\n"
        "  WHERE canonical_name = points.name AND source_protocol = points.protocol\n"
        "    AND observed_timestamp <= $__timeTo()\n"
        "  ORDER BY observed_timestamp DESC, id DESC LIMIT 1\n"
        ") latest ON true ORDER BY points.name, points.protocol"
    )


def _safety_sql() -> str:
    names = (
        "permissive.chiller.pump_running", "permissive.chiller.minimum_flow",
        "permissive.chiller.no_hard_trip", "interlock.chiller.loss_of_flow",
        "interlock.chiller.pump_unavailable", "alarm.chws_high", "alarm.chws_low",
        "alarm.loss_of_flow", "alarm.chiller_tripped",
    )
    rows = ", ".join(f"({_literal(name)})" for name in names)
    return (
        'SELECT points.name AS "Condition",\n'
        "  CASE WHEN quality <> 'GOOD' OR value_boolean IS NULL THEN 'UNKNOWN'\n"
        "       WHEN points.name LIKE 'permissive.%' AND value_boolean THEN 'SATISFIED'\n"
        "       WHEN points.name LIKE 'permissive.%' THEN 'NOT SATISFIED'\n"
        "       WHEN value_boolean THEN 'ACTIVE' ELSE 'INACTIVE' END AS \"State\",\n"
        "  COALESCE(quality, 'NO OBSERVATION') AS \"Quality\", "
        'observed_timestamp AS "Observed UTC"\n'
        f"FROM (VALUES {rows}) AS points(name)\n"
        "LEFT JOIN LATERAL (\n"
        f"  SELECT quality, value_boolean, observed_timestamp FROM {TABLE}\n"
        "  WHERE canonical_name = points.name AND source_protocol = 'OPC_UA'\n"
        "    AND observed_timestamp <= $__timeTo()\n"
        "  ORDER BY observed_timestamp DESC, id DESC LIMIT 1\n"
        ") latest ON true ORDER BY points.name"
    )


def _table_options() -> dict[str, object]:
    return {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}}


def _overview() -> _Dashboard:
    d = _Dashboard("blackstart-plant")
    d.text(
        "SIMULATED PLANT · READ ONLY",
        (
            "**BLACKSTART** · Chilled-water engineering laboratory\n\n"
            "Live values are the latest stored observations. Use source health and signal age "
            "together: a stable OPC UA tag can stop notifying while its session stays healthy."
        ),
        (0, 0, 24, 3),
    )
    for title, name, unit, x, width, color in (
        ("CHWS temperature", "plant.chws.temperature", "celsius", 0, 5, "blue"),
        ("CHWR temperature", "plant.chwr.temperature", "celsius", 5, 5, "light-blue"),
        ("Applied CHWS setpoint", "control.chws.applied_setpoint", "celsius", 10, 4, "white"),
        ("P-101 flow", "pump.p101.flow", "suffix:kg/s", 14, 5, "cyan"),
        ("Actual cooling", "chiller.ch01.actual_cooling", "suffix:kW", 19, 5, "blue"),
    ):
        d.stat(title, name, (x, 3, width, 5), unit=unit, color=color)
    for title, name, x in (
        ("P-101 state", "pump.p101.state", 0),
        ("CH-01 state", "chiller.ch01.state", 4),
        ("Applied control mode", "control.chws.mode", 8),
    ):
        d.stat(title, name, (x, 8, 4, 4), kind="state")
    d.stat("Pump final command", "pump.p101.command", (12, 8, 4, 4), unit="percent")
    d.stat("Chiller final command", "chiller.ch01.command", (16, 8, 4, 4), unit="percent")
    d.stat("External heat load", "plant.heat_load", (20, 8, 4, 4), unit="suffix:kW")
    d.trend(
        "CHWS / CHWR and applied setpoint",
        [
            ("plant.chws.temperature", "CHWS"),
            ("plant.chwr.temperature", "CHWR"),
            ("control.chws.applied_setpoint", "Applied setpoint"),
        ],
        (0, 12, 16, 9),
        unit="celsius",
    )
    d.text(
        "Physical flow path",
        (
            "**Building / heat load** → **CHWR** → **P-101 pump** → "
            "**CH-01 evaporator** → **CHWS** → **Building**\n\n"
            "Two mixed water inventories; algebraic pump flow and a flow/temperature-limited "
            "evaporator. This schematic adds no sensors or equipment."
        ),
        (16, 12, 8, 5),
    )
    d.stat("Chiller trip", "alarm.chiller_tripped", (16, 17, 4, 4), kind="trip")
    d.panel(
        "CHWS signal age",
        "stat",
        (20, 17, 4, 4),
        [_sql(age_sql("plant.chws.temperature"), table=True)],
        unit="s",
        description=(
            "Wall UTC now minus the latest stored CHWS observed UTC. This is signal age, "
            "not source connectivity or synthetic simulation time. "
            "Stable UA values may age normally."
        ),
        options={
            "reduceOptions": {"calcs": ["last"], "fields": "", "values": False},
            "colorMode": "none",
            "graphMode": "none",
            "textMode": "value",
        },
    )
    for title, expr, x in (
        ("OPC UA source", 'blackstart_edge_source_up{protocol="opcua"}', 0),
        ("Modbus source", 'blackstart_edge_source_up{protocol="modbus"}', 6),
        ("PostgreSQL", "blackstart_postgres_up", 12),
        ("MQTT", "blackstart_mqtt_up", 18),
    ):
        d.health_stat(
            title,
            expr,
            (x, 21, 6, 3),
            up=True,
            description=(
                "Current process health snapshot scraped by Prometheus. Independent of tag age. "
                "Missing/NaN is unknown, not healthy or zero."
            ),
        )
    d.panel(
        "Current safety conditions",
        "table",
        (0, 24, 12, 9),
        [_sql(_safety_sql(), table=True)],
        options=_table_options(),
        defaults={"mappings": _mappings()},
    )
    d.panel(
        "Latest observation quality",
        "table",
        (12, 24, 12, 9),
        [_sql(_latest_quality_sql(), table=True)],
        options=_table_options(),
        defaults={"mappings": _mappings()},
    )
    return d


def _controls() -> _Dashboard:
    d = _Dashboard("blackstart-controls")
    d.text(
        "CONTROL AUTHORITY · OBSERVATION ONLY",
        (
            "PID calculation → command ownership → equipment sequencing → hard safety gate → "
            "final physical command. **PlantController.step** remains the only final command path. "
            "All panel states come from existing Phase 2 observations; "
            "there are no command buttons."
        ),
        (0, 0, 24, 3),
    )
    d.trend(
        "PID process variable and applied setpoint",
        [
            ("control.chws.process_variable", "PID PV"),
            ("control.chws.applied_setpoint", "Applied setpoint"),
        ],
        (0, 3, 12, 8),
        unit="celsius",
    )
    d.trend(
        "PID output versus final chiller command",
        [
            ("control.chws.output", "PID output"),
            ("chiller.ch01.command", "Final chiller command"),
        ],
        (12, 3, 12, 8),
        unit="percent",
        description=(
            "PID calculation and final physical command are distinct. Sequencing, ownership and "
            "hard interlocks can make them differ. Observed UTC; failed observations are gaps."
        ),
    )
    d.trend(
        "PID contributions",
        [
            ("control.chws.p_term", "P"),
            ("control.chws.i_term", "I"),
            ("control.chws.d_term", "D"),
        ],
        (0, 11, 16, 7),
        unit="percent",
    )
    d.trend(
        "Control error · PV minus SP",
        [
            ("control.chws.error", "Temperature error"),
        ],
        (16, 11, 8, 7),
        unit="suffix:K",
    )
    d.timeline(
        "Mode, ownership and equipment sequencing",
        [
            ("control.chws.mode", "Applied mode"),
            ("pump.p101.owner", "P-101 owner"),
            ("chiller.ch01.owner", "CH-01 owner"),
            ("pump.p101.state", "P-101 state"),
            ("chiller.ch01.state", "CH-01 state"),
        ],
        (0, 18, 24, 9),
    )
    permissives = [
        ("permissive.chiller.pump_running", "Pump running proof"),
        ("permissive.chiller.minimum_flow", "Minimum flow proof"),
        ("permissive.chiller.no_hard_trip", "No hard trip"),
    ]
    interlocks = [
        ("interlock.chiller.loss_of_flow", "Loss of flow"),
        ("interlock.chiller.pump_unavailable", "Pump unavailable"),
    ]
    for i, (name, label) in enumerate(permissives):
        d.stat(label, name, (i * 4, 27, 4, 4), kind="permissive")
    for i, (name, label) in enumerate(interlocks):
        d.stat(label, name, (12 + i * 4, 27, 4, 4), kind="interlock")
    d.stat("Chiller trip", "alarm.chiller_tripped", (20, 27, 4, 4), kind="trip")
    d.timeline("Permissive proof history", permissives, (0, 31, 12, 7), kind="permissive")
    d.timeline("Interlock activation history", interlocks, (12, 31, 12, 7), kind="interlock")
    alarms = [
        ("alarm.chws_high", "CHWS high"),
        ("alarm.chws_low", "CHWS low"),
        ("alarm.loss_of_flow", "Loss of flow alarm"),
        ("alarm.chiller_tripped", "Chiller tripped"),
    ]
    for i, (name, label) in enumerate(alarms):
        d.stat(label, name, (i * 6, 38, 6, 4), kind="alarm")
    d.timeline("Alarm state history", alarms, (0, 42, 12, 9), kind="alarm")
    d.panel(
        "Recent alarm observations",
        "table",
        (12, 42, 12, 9),
        [
            _sql(
                'SELECT observed_timestamp AS "Observed UTC", canonical_name AS "Alarm",\n'
                "  CASE WHEN quality <> 'GOOD' OR value_boolean IS NULL THEN 'UNKNOWN'\n"
                "       WHEN value_boolean THEN 'ACTIVE' ELSE 'INACTIVE' END AS \"State\",\n"
                '  quality AS "Quality", source_protocol AS "Source"\n'
                f"FROM {TABLE} WHERE canonical_name LIKE 'alarm.%'\n"
                "  AND $__timeFilter(observed_timestamp)\n"
                "ORDER BY observed_timestamp DESC, id DESC LIMIT 200",
                table=True,
            )
        ],
        options=_table_options(),
        defaults={"mappings": _mappings()},
        description=(
            "Persisted alarm observations, including bad quality. Not an acknowledgment log or "
            "a new alarm engine. Alarm state comes only from existing Phase 2 emitted tags."
        ),
    )
    return d


def _history() -> _Dashboard:
    d = _Dashboard("blackstart-history")
    d.text(
        "ENGINEERING HISTORY · OBSERVED UTC",
        (
            "The time picker uses **edge observed UTC**. UA source timestamps use a synthetic "
            "year-2000 simulation epoch and are never the wall-clock axis. Display buckets average "
            "GOOD values; any failed observation creates a gap. OPC UA and Modbus observe "
            "independently and need not sample the same instant."
        ),
        (0, 0, 24, 3),
    )
    specs = [
        (
            "Thermal inventories and applied setpoint",
            [
                ("plant.chws.temperature", "CHWS"),
                ("plant.chwr.temperature", "CHWR"),
                ("control.chws.applied_setpoint", "Applied setpoint"),
                ("chiller.ch01.leaving_temperature", "Evaporator leaving"),
            ],
            "celsius",
            (0, 3, 16, 9),
        ),
        (
            "Heat load and actual cooling",
            [
                ("plant.heat_load", "External heat load"),
                ("chiller.ch01.actual_cooling", "Actual cooling"),
            ],
            "suffix:kW",
            (16, 3, 8, 9),
        ),
        ("P-101 mass flow", [("pump.p101.flow", "Mass flow")], "suffix:kg/s", (0, 12, 6, 7)),
        ("P-101 differential head", [("pump.p101.head", "Head")], "lengthm", (6, 12, 6, 7)),
        (
            "P-101 differential pressure",
            [
                ("pump.p101.differential_pressure", "Differential pressure"),
            ],
            "pressurekpa",
            (12, 12, 6, 7),
        ),
        (
            "P-101 applied command",
            [("pump.p101.command", "Applied speed")],
            "percent",
            (18, 12, 6, 7),
        ),
        (
            "Chiller requested and actual cooling",
            [
                ("chiller.ch01.requested_cooling", "Requested cooling"),
                ("chiller.ch01.actual_cooling", "Actual cooling"),
            ],
            "suffix:kW",
            (0, 19, 12, 8),
        ),
        (
            "Chiller final physical command",
            [("chiller.ch01.command", "Final command")],
            "percent",
            (12, 19, 12, 8),
        ),
    ]
    for title, series, unit, grid in specs:
        d.trend(title, series, grid, unit=unit)
    d.trend(
        "Independent protocol observations · P-101 flow",
        [
            ("pump.p101.flow", "OPC UA"),
            ("pump.p101.flow", "Modbus"),
        ],
        (0, 27, 16, 8),
        unit="suffix:kg/s",
        protocols=["OPC_UA", "MODBUS_TCP"],
        description=(
            "Independent acquisitions, compared on edge observed UTC. No exact synchronization "
            "is implied; Modbus 0.01 kg/s quantization and sampling moments can differ."
        ),
    )
    d.trend(
        "Simulation progression · not wall time",
        [
            ("system.simulation_time", "Completed simulation boundary"),
        ],
        (16, 27, 8, 8),
        unit="s",
    )
    d.timeline("Chiller operating state", [("chiller.ch01.state", "CH-01")], (0, 35, 24, 5))
    return d


def _health() -> _Dashboard:
    d = _Dashboard("blackstart-health")
    d.text(
        "ACQUISITION → PERSISTENCE → DISTRIBUTION",
        (
            "OPC UA and Modbus feed one read-only edge gateway; PostgreSQL commits telemetry "
            "and outbox intent atomically; MQTT publishes committed bytes. **Signal age**, "
            "**source health**, **pipeline health** and **processing latency** "
            "are separate concepts. "
            "An unavailable metric is not zero. Counters reset when the service process restarts."
        ),
        (0, 0, 24, 3),
    )
    for title, expr, x in (
        ("Telemetry exporter scrape", 'up{job="blackstart-telemetry"}', 0),
        ("OPC UA acquisition", 'blackstart_edge_source_up{protocol="opcua"}', 4),
        ("Modbus acquisition", 'blackstart_edge_source_up{protocol="modbus"}', 8),
        ("PostgreSQL sink", "blackstart_postgres_up", 12),
        ("MQTT sink", "blackstart_mqtt_up", 16),
        ("Metrics collection", "blackstart_metrics_collection_up", 20),
    ):
        d.health_stat(title, expr, (x, 3, 4, 4), up=True)
    d.prom_trend(
        "Source health · independent protocol sessions",
        [
            ('blackstart_edge_source_up{protocol="opcua"}', "OPC UA"),
            ('blackstart_edge_source_up{protocol="modbus"}', "Modbus"),
        ],
        (0, 7, 12, 7),
        unit="none",
        description=(
            "Existing source healthy snapshot: connected without an acquisition error. "
            "A stable old OPC UA tag is not evidence that this session is disconnected."
        ),
    )
    d.prom_trend(
        "Source reconnects and communication failures",
        [
            ("blackstart_edge_source_reconnects_total", "{{protocol}} reconnects"),
            ("blackstart_edge_source_failures_total", "{{protocol}} failures"),
        ],
        (12, 7, 12, 7),
    )
    d.prom_trend(
        "Time since successful receive",
        [
            (
                "time() - blackstart_edge_source_last_receive_timestamp_seconds",
                "{{protocol}} receive age",
            ),
        ],
        (0, 14, 12, 7),
        unit="s",
        description=(
            "Wall time since any successful source receive; not the age of every tag. "
            "OPC UA StatusValue subscriptions do not notify unchanged values at every scan."
        ),
    )
    d.prom_trend(
        "Edge FIFO occupancy",
        [
            ("blackstart_edge_buffer_records", "Edge FIFO records"),
        ],
        (12, 14, 12, 7),
        unit="short",
    )
    d.prom_trend(
        "Explicit memory losses",
        [
            ("blackstart_edge_buffer_dropped_total", "Edge drops"),
            ("blackstart_telemetry_ingress_dropped_total", "Ingress drops"),
            ("blackstart_telemetry_shutdown_unconfirmed_total", "Shutdown unconfirmed"),
        ],
        (0, 21, 12, 7),
        description=(
            "Cumulative process-local loss accounting. Shutdown unconfirmed does not prove that "
            "a transaction failed to commit; commit acknowledgments can be lost."
        ),
    )
    d.prom_trend(
        "Replay suppression and bounded-window eviction",
        [
            ("blackstart_edge_duplicate_records_total", "Edge duplicates"),
            ("blackstart_edge_dedupe_evictions_total", "Dedupe evictions"),
            ("blackstart_telemetry_duplicates_total", "Database duplicates"),
        ],
        (12, 21, 12, 7),
    )
    d.prom_trend(
        "PostgreSQL and MQTT availability",
        [
            ("blackstart_postgres_up", "PostgreSQL"),
            ("blackstart_mqtt_up", "MQTT"),
        ],
        (0, 28, 12, 7),
        unit="none",
    )
    d.prom_trend(
        "Committed and published event rates",
        [
            ("rate(blackstart_telemetry_ingested_total[$__rate_interval])", "Committed events/s"),
            ("rate(blackstart_telemetry_published_total[$__rate_interval])", "Published events/s"),
        ],
        (12, 28, 12, 7),
        unit="ops",
    )
    d.health_stat("Pending MQTT outbox", "blackstart_mqtt_outbox_pending", (0, 35, 6, 4))
    d.health_stat(
        "Oldest pending outbox age",
        "blackstart_telemetry_outbox_oldest_age_seconds",
        (6, 35, 6, 4),
        unit="s",
    )
    d.health_stat(
        "Last PostgreSQL success age",
        "time() - blackstart_postgres_last_success_timestamp_seconds",
        (12, 35, 6, 4),
        unit="s",
    )
    d.health_stat(
        "Last MQTT success age",
        "time() - blackstart_mqtt_last_success_timestamp_seconds",
        (18, 35, 6, 4),
        unit="s",
    )
    d.prom_trend(
        "Backlog while broker is unavailable",
        [
            ("blackstart_mqtt_outbox_pending", "Pending rows"),
        ],
        (0, 39, 12, 7),
    )
    d.prom_trend(
        "Independent sink failure totals",
        [
            ("blackstart_postgres_failures_total", "PostgreSQL failures"),
            ("blackstart_mqtt_publish_failures_total", "MQTT failures"),
        ],
        (12, 39, 12, 7),
    )
    d.prom_trend(
        "Observed-to-commit latency · p95",
        [
            (
                "histogram_quantile(0.95, sum by (le) "
                "(rate(blackstart_telemetry_ingest_latency_seconds_bucket[$__rate_interval])))",
                "Commit latency p95",
            ),
        ],
        (0, 46, 12, 7),
        unit="s",
        description=(
            "Real edge observed UTC to successful PostgreSQL commit completion, as measured "
            "by the service. Never calculated from synthetic UA source time."
        ),
    )
    d.prom_trend(
        "Outbox creation-to-MQTT acknowledgment latency · p95",
        [
            (
                "histogram_quantile(0.95, sum by (le) "
                "(rate(blackstart_telemetry_publish_latency_seconds_bucket[$__rate_interval])))",
                "MQTT acknowledgment latency p95",
            ),
        ],
        (12, 46, 12, 7),
        unit="s",
        description=(
            "Durable outbox row creation UTC to acknowledged MQTT QoS 1 publication. Includes "
            "outbox waiting time; excludes acquisition-to-database time. Replayed publications "
            "are delivery attempts, not unique events. Never uses synthetic UA source time."
        ),
    )
    d.panel(
        "Quality and provenance · selected range",
        "table",
        (0, 53, 12, 8),
        [
            _sql(
                'SELECT source_protocol AS "Source", quality AS "Quality", '
                'count(*) AS "Observations"\n'
                f"FROM {TABLE} WHERE $__timeFilter(observed_timestamp)\n"
                "GROUP BY source_protocol, quality ORDER BY source_protocol, quality",
                table=True,
            )
        ],
        options=_table_options(),
        defaults={"mappings": _mappings()},
    )
    d.panel(
        "Latest observation quality",
        "table",
        (12, 53, 12, 8),
        [_sql(_latest_quality_sql(), table=True)],
        options=_table_options(),
        defaults={"mappings": _mappings()},
    )
    d.health_stat(
        "Process uptime",
        'time() - process_start_time_seconds{job="blackstart-telemetry"}',
        (0, 61, 6, 4),
        unit="s",
        description="Telemetry process uptime; independent of the Prometheus monitoring process.",
    )
    d.health_stat(
        "Process restarts in visible range",
        'changes(process_start_time_seconds{job="blackstart-telemetry"}[$__range])',
        (6, 61, 6, 4),
        description=(
            "Changes in the telemetry process start timestamp observed by Prometheus. "
            "Restarts outside scrape history cannot be reconstructed."
        ),
    )
    d.health_stat(
        "Metrics snapshot age",
        "time() - blackstart_metrics_last_collection_timestamp_seconds",
        (12, 61, 6, 4),
        unit="s",
    )
    d.health_stat("Prometheus scrape", 'up{job="prometheus"}', (18, 61, 6, 4), up=True)
    d.health_stat("Committed events", "blackstart_telemetry_ingested_total", (0, 65, 6, 4))
    d.health_stat("Published events", "blackstart_telemetry_published_total", (6, 65, 6, 4))
    d.health_stat("Ingest replays", "blackstart_telemetry_duplicates_total", (12, 65, 6, 4))
    d.health_stat(
        "Timing observer errors", "sum(blackstart_metrics_observer_errors_total)",
        (18, 65, 6, 4), description=(
            "Instrumentation callback failures are counted independently and cannot stop "
            "durable delivery. A nonzero count also marks metrics collection unhealthy."
        ),
    )
    return d


def dashboards() -> dict[str, dict[str, object]]:
    """Return fresh classic Grafana documents, keyed by their stable dashboard UIDs."""
    return {
        dashboard.uid: dashboard.document()
        for dashboard in (_overview(), _controls(), _history(), _health())
    }


def query_targets() -> list[tuple[str, int, dict[str, object]]]:
    """Enumerate (dashboard UID, panel ID, target) for real Grafana API acceptance."""
    return [
        query
        for dashboard in (_overview(), _controls(), _history(), _health())
        for query in dashboard.queries
    ]


def write_dashboards(directory: Path | None = None) -> None:
    destination = (
        directory or Path(__file__).resolve().parents[2] / "observability/grafana/dashboards"
    )
    destination.mkdir(parents=True, exist_ok=True)
    for uid, document in dashboards().items():
        (destination / DASHBOARD_FILES[uid]).write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        )


if __name__ == "__main__":
    write_dashboards()
