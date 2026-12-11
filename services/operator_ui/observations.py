"""The workstation reads owner snapshots and bounded, role-scoped history."""

import json
from datetime import UTC, datetime
from pathlib import Path

import asyncpg

from packages.edge.models import SourceProtocol
from services.ai_investigator.history import (
    _HISTORY,
    HistoryConfigurationError,
    _observation,
)
from services.ai_investigator.models import Window

STALE_AFTER_S = 4
HISTORY_POINTS = 240
QUERY_DEADLINE_MS = "2500"


def live_snapshot(path: Path, *, now: datetime | None = None) -> dict[str, object]:
    try:
        data = json.loads(path.read_text())
        age = (
            (now or datetime.now(UTC)) - datetime.fromisoformat(data["observed_at"])
        ).total_seconds()
    except (OSError, ValueError, KeyError, TypeError):
        return {"connection": "unavailable", "age_s": None, "signals": {}}
    return {**data, "age_s": age, "connection": "live" if 0 <= age <= STALE_AFTER_S else "stale"}


async def history(dsn: str, window: Window, name: str, source: SourceProtocol) -> dict[str, object]:
    connection = await asyncpg.connect(
        dsn,
        timeout=3,
        command_timeout=3,
        server_settings={"statement_timeout": QUERY_DEADLINE_MS, "search_path": "pg_catalog"},
    )
    try:
        async with connection.transaction(readonly=True):
            if await connection.fetchval("SELECT current_user") != "blackstart_investigator":
                raise HistoryConfigurationError("dedicated reader required")
            # Bucket by wall-clock observed timestamp. Keep the latest original row per
            # bucket, even when bad. A bad bucket terminates the line on the browser.
            rows = await connection.fetch(
                f"""
                SELECT DISTINCT ON (bucket) *,
                    date_bin($6::interval, observed_timestamp, $2) AS bucket
                FROM ({_HISTORY}) AS observations
                ORDER BY bucket, observed_timestamp DESC, event_id DESC
                LIMIT {HISTORY_POINTS + 1}
                """,
                name,
                window.start,
                window.end,
                source.value,
                str(window.source_run_id) if window.source_run_id else None,
                (window.end - window.start) / HISTORY_POINTS,
            )
    finally:
        await connection.close(timeout=1)
    samples = [_observation(row, window).model_dump(mode="json") for row in rows[:HISTORY_POINTS]]
    return {"window": window.model_dump(mode="json"), "observations": samples}
