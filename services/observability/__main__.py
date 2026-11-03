"""Real Phase 6 acceptance, long-lived local lab, or datasource-role provisioning."""

import argparse
import asyncio
import os
from pathlib import Path

from packages.telemetry.config import DatabaseConfig
from packages.telemetry.repository import TelemetryRepository
from services.observability.development import provision_reader


async def provision(dsn: str, password: str, isolated: bool) -> None:
    repository = TelemetryRepository(DatabaseConfig(dsn))
    try:
        await repository.initialize()
        await provision_reader(dsn, password, isolated=isolated)
    finally:
        await repository.close()
    print("Migrated history and provisioned Grafana SELECT-only datasource role", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true", help="keep the isolated lab running")
    parser.add_argument("--screenshots", type=Path, help="capture all four real Grafana dashboards")
    parser.add_argument("--provision", action="store_true", help="migrate and provision only")
    parser.add_argument(
        "--isolated-database",
        action="store_true",
        help="also tighten PUBLIC CREATE/TEMP on this stack's dedicated database",
    )
    args = parser.parse_args()
    try:
        if args.provision:
            dsn = os.environ.get("BLACKSTART_POSTGRES_DSN")
            password = os.environ.get("BLACKSTART_GRAFANA_DB_PASSWORD")
            if not dsn or not password:
                parser.error("provisioning requires POSTGRES_DSN and GRAFANA_DB_PASSWORD env vars")
            asyncio.run(provision(dsn, password, args.isolated_database))
        else:
            from services.observability.demo import demonstrate

            asyncio.run(demonstrate(serve=args.serve, screenshots=args.screenshots))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
