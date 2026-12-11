"""Initialize dedicated workstation historian roles and a detached starter checkpoint."""

import asyncio
import os
from pathlib import Path

import asyncpg

from services.digital_twin.checkpoint import capture_checkpoint, save_checkpoint
from services.fault_lab.experiment import Experiment
from services.fault_lab.scenario import load
from services.observability.__main__ import provision


async def initialize(dsn: str, grafana_password: str, reader_password: str) -> None:
    # The isolated-database option tightens PUBLIC before the view performs ACL checks.
    await provision(dsn, grafana_password, isolated=True)
    connection = await asyncpg.connect(dsn, timeout=5)
    try:
        if not await connection.fetchval(
            "SELECT EXISTS(SELECT FROM pg_roles WHERE rolname='blackstart_investigator')"
        ):
            await connection.execute("CREATE ROLE blackstart_investigator LOGIN")
        statement = await connection.fetchval(
            "SELECT format('ALTER ROLE blackstart_investigator WITH LOGIN PASSWORD %L', $1::text)",
            reader_password,
        )
        await connection.execute(statement)
        sql = Path("docs/sql/investigator_reader.sql").read_text()
        await connection.execute(sql)
    finally:
        await connection.close()


def starter(path: Path) -> None:
    if path.exists():
        return
    scenario, _ = load("baseline_normal")
    experiment = Experiment(scenario, 42)
    for _ in range(300):
        experiment.step()
    save_checkpoint(capture_checkpoint(experiment), path)


def main() -> None:
    asyncio.run(
        initialize(
            os.environ["BLACKSTART_POSTGRES_DSN"],
            os.environ["BLACKSTART_GRAFANA_DB_PASSWORD"],
            os.environ["BLACKSTART_INVESTIGATOR_DB_PASSWORD"],
        )
    )
    starter(Path(os.environ["BLACKSTART_STARTER_CHECKPOINT"]))


if __name__ == "__main__":
    main()
