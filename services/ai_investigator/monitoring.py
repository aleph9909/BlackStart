"""Read Phase 6 Prometheus samples at the selected wall-clock interval end."""

import json
import math
from datetime import UTC, datetime
from typing import Literal

import httpx

from services.ai_investigator.models import Window

type Scope = Literal["sources", "pipeline"]

_METRICS: dict[Scope, tuple[str, ...]] = {
    "sources": (
        "blackstart_edge_source_up",
        "blackstart_edge_source_reconnects_total",
        "blackstart_edge_source_failures_total",
        "blackstart_edge_source_last_receive_timestamp_seconds",
        "blackstart_edge_buffer_records",
        "blackstart_edge_buffer_dropped_total",
    ),
    "pipeline": (
        "blackstart_postgres_up",
        "blackstart_mqtt_up",
        "blackstart_mqtt_outbox_pending",
        "blackstart_telemetry_outbox_oldest_age_seconds",
        "blackstart_mqtt_publish_failures_total",
        "blackstart_postgres_failures_total",
        "blackstart_telemetry_ingress_records",
        "blackstart_telemetry_ingress_dropped_total",
        "blackstart_telemetry_ingested_total",
        "blackstart_telemetry_published_total",
        "blackstart_postgres_last_success_timestamp_seconds",
        "blackstart_mqtt_last_success_timestamp_seconds",
        "blackstart_telemetry_ingest_latency_seconds_sum",
        "blackstart_telemetry_ingest_latency_seconds_count",
        "blackstart_telemetry_publish_latency_seconds_sum",
        "blackstart_telemetry_publish_latency_seconds_count",
    ),
}


async def health(
    url: str | None,
    job: str,
    scope: Scope,
    window: Window,
) -> list[dict[str, object]]:
    if url is None:
        return []
    names = _METRICS[scope]
    elapsed_s = max(1, min(120, math.ceil((window.end - window.start).total_seconds())))
    selector = '{__name__=~"' + "|".join(names) + '",job=' + json.dumps(job) + "}"
    params = {"query": f"{selector}[{elapsed_s}s]", "time": window.end.isoformat()}
    async with (
        httpx.AsyncClient(timeout=3, follow_redirects=False, trust_env=False) as client,
        client.stream("GET", url.rstrip("/") + "/api/v1/query", params=params) as res,
    ):
        res.raise_for_status()
        payload = bytearray()
        async for chunk in res.aiter_bytes(chunk_size=8192):
            payload.extend(chunk)
            if len(payload) > 256 * 1024:
                raise ValueError("monitoring payload exceeds limit")
    decoded = json.loads(payload)
    if decoded["status"] != "success" or decoded["data"]["resultType"] != "matrix":
        raise ValueError("monitoring query did not return samples")
    results: list[dict[str, object]] = []
    for series in decoded["data"]["result"][:32]:
        labels = series["metric"]
        name, protocol = labels.get("__name__"), labels.get("protocol")
        if name not in names or protocol not in {None, "opcua", "modbus"}:
            continue
        values = [
            (stamp, value)
            for stamp, value in series["values"]
            if window.start.timestamp() <= stamp <= window.end.timestamp()
        ]
        if values:
            first, last = values[0], values[-1]
            numeric = float(last[1])
            finite = [
                (stamp, float(value)) for stamp, value in values if math.isfinite(float(value))
            ]
            low = min(finite, key=lambda pair: pair[1]) if finite else None
            high = max(finite, key=lambda pair: pair[1]) if finite else None
            results.append(
                {
                    "metric": name,
                    "protocol": protocol,
                    "job": job,
                    "series": len(results) + 1,
                    "minimum": low[1] if low else None,
                    "maximum": high[1] if high else None,
                    "minimum_sampled_at": datetime.fromtimestamp(low[0], UTC).isoformat()
                    if low
                    else None,
                    "maximum_sampled_at": datetime.fromtimestamp(high[0], UTC).isoformat()
                    if high
                    else None,
                    "sampled_at": datetime.fromtimestamp(last[0], UTC).isoformat(),
                    "value": numeric if math.isfinite(numeric) else None,
                    "initial_value": float(first[1]) if math.isfinite(float(first[1])) else None,
                    "initial_sampled_at": datetime.fromtimestamp(first[0], UTC).isoformat(),
                }
            )
    return results
