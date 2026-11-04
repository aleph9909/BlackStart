"""Disposable native Grafana/Prometheus processes and least-privilege database setup.

This development harness never downloads software implicitly, touches an existing
cluster, or gives the Grafana datasource the telemetry writer's credentials.
"""

import asyncio
import json
import os
import shutil
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import asyncpg

from services.telemetry_pipeline.development import Process, free_port

REPOSITORY = Path(__file__).resolve().parents[2]
GRAFANA_ROLE = "blackstart_grafana"


def _binary(variable: str, name: str) -> str:
    binary = os.environ.get(variable) or shutil.which(name)
    if binary is None or not Path(binary).is_file():
        raise RuntimeError(f"{name} required; run observability/install-native.sh; set {variable}")
    return binary


def grafana_bin() -> str:
    return _binary("BLACKSTART_GRAFANA_BIN", "grafana")


def prometheus_bin() -> str:
    return _binary("BLACKSTART_PROMETHEUS_BIN", "prometheus")


async def api(base: str, path: str, payload: dict[str, object] | None = None) -> dict[str, object]:
    """HTTP boundary, kept off the same event loop as acquisition and the simulator."""

    def read() -> dict[str, object]:
        request = Request(
            base + path,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=15) as response:
                decoded: object = json.load(response)
        except HTTPError as error:
            error.add_note(error.read().decode("utf-8", errors="replace")[:4000])
            raise
        if not isinstance(decoded, dict) or any(not isinstance(k, str) for k in decoded):
            raise ValueError("server returned a non-object JSON response")
        return {str(key): value for key, value in decoded.items()}

    return await asyncio.to_thread(read)


async def provision_reader(dsn: str, password: str, *, isolated: bool = False) -> None:
    """Grant the datasource only schema USAGE and SELECT on typed history.

    The role has no membership or grant option. No default privileges grant access
    to future tables. PUBLIC policy is tightened only for this lab's own database.
    """
    connection = await asyncpg.connect(dsn)
    try:
        # Password is a SQL literal, never a shell fragment or logged argument.
        escaped = password.replace("'", "''")
        async with connection.transaction():
            exists = await connection.fetchval(
                "SELECT 1 FROM pg_roles WHERE rolname=$1", GRAFANA_ROLE
            )
            if exists:
                unsafe = await connection.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM pg_auth_members "
                    "WHERE member=(SELECT oid FROM pg_roles WHERE rolname=$1)) OR EXISTS "
                    "(SELECT 1 FROM pg_shdepend WHERE refclassid='pg_authid'::regclass "
                    "AND refobjid=(SELECT oid FROM pg_roles WHERE rolname=$1) AND deptype='o')",
                    GRAFANA_ROLE,
                )
                if unsafe:
                    raise ValueError("existing Grafana role has memberships or owns objects")
            else:
                await connection.execute(f"CREATE ROLE {GRAFANA_ROLE} LOGIN")
            await connection.execute(
                f"ALTER ROLE {GRAFANA_ROLE} WITH LOGIN PASSWORD '{escaped}' "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
            )
            await connection.execute(
                f"ALTER ROLE {GRAFANA_ROLE} SET default_transaction_read_only = on"
            )
            await connection.execute(f"REVOKE ALL ON SCHEMA blackstart FROM {GRAFANA_ROLE}")
            await connection.execute(
                f"REVOKE ALL ON ALL TABLES IN SCHEMA blackstart FROM {GRAFANA_ROLE}"
            )
            await connection.execute(
                f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA blackstart FROM {GRAFANA_ROLE}"
            )
            await connection.execute(f"GRANT USAGE ON SCHEMA blackstart TO {GRAFANA_ROLE}")
            await connection.execute(
                f"GRANT SELECT ON blackstart.telemetry_events TO {GRAFANA_ROLE}"
            )
            if isolated:
                database: str = await connection.fetchval("SELECT current_database()")
                quoted = '"' + database.replace('"', '""') + '"'
                await connection.execute(f"REVOKE TEMPORARY ON DATABASE {quoted} FROM PUBLIC")
                await connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
                await connection.execute("REVOKE CREATE ON SCHEMA blackstart FROM PUBLIC")
            # NOINHERIT does not suppress PUBLIC grants. Refuse an unsafe shared
            # schema policy without changing privileges belonging to other users.
            unsafe_public = await connection.fetchval(
                "SELECT has_schema_privilege($1, 'blackstart', 'CREATE') OR EXISTS ("
                "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE CASE WHEN n.nspname='blackstart' "
                "AND c.relkind IN ('r','p','v','m','f') THEN "
                "CASE WHEN c.relname='telemetry_events' THEN has_table_privilege($1,c.oid,"
                "'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') ELSE "
                "has_table_privilege($1,c.oid,"
                "'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') END "
                "ELSE false END) OR EXISTS ("
                "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE CASE WHEN n.nspname='blackstart' AND c.relkind='S' "
                "THEN has_sequence_privilege($1,c.oid,'USAGE,SELECT,UPDATE') ELSE false END)",
                GRAFANA_ROLE,
            )
            if unsafe_public:
                raise ValueError("PUBLIC privileges prevent a SELECT-only Grafana history role")
    finally:
        await connection.close()


class ConfiguredProcess(Process):
    def __init__(self, arguments: list[str], log: Path, environment: dict[str, str]) -> None:
        super().__init__(arguments, log)
        self.environment = environment

    async def start(self) -> None:
        if self.process is not None and self.process.returncode is None:
            raise RuntimeError("lab process is already running")
        with self.log.open("ab") as output:
            self.process = await asyncio.create_subprocess_exec(
                *self.arguments, stdout=output, stderr=output, env=self.environment
            )
        try:
            async with asyncio.timeout(45):
                while True:
                    self.check()
                    try:
                        await api(self.url, self.health_path)
                        return
                    except (OSError, URLError, TimeoutError):
                        await asyncio.sleep(0.1)
        except BaseException:
            await self.stop()
            raise

    @property
    def url(self) -> str:
        raise NotImplementedError

    @property
    def health_path(self) -> str:
        raise NotImplementedError


class Prometheus(ConfiguredProcess):
    health_path = "/api/v1/status/buildinfo"

    def __init__(self, directory: Path, metrics_port: int) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        config = directory / "prometheus.yml"
        config.write_text(
            "global:\n  scrape_interval: 1s\n  evaluation_interval: 1s\n"
            "scrape_configs:\n"
            "  - job_name: blackstart-telemetry\n"
            f"    static_configs:\n      - targets: ['127.0.0.1:{metrics_port}']\n"
            "  - job_name: prometheus\n"
            f"    static_configs:\n      - targets: ['127.0.0.1:{self.port}']\n"
        )
        super().__init__(
            [
                prometheus_bin(),
                f"--config.file={config}",
                f"--storage.tsdb.path={directory / 'data'}",
                "--storage.tsdb.retention.time=1d",
                f"--web.listen-address=127.0.0.1:{self.port}",
            ],
            directory / "prometheus.log",
            dict(os.environ),
        )

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


class Grafana(ConfiguredProcess):
    health_path = "/api/health"

    def __init__(
        self, directory: Path, *, postgres_port: int, password: str, prometheus_url: str
    ) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        binary = grafana_bin()
        home = Path(os.environ.get("BLACKSTART_GRAFANA_HOME", str(Path(binary).parent.parent)))
        config = directory / "grafana.ini"
        config.write_text(
            f"[paths]\ndata = {directory / 'data'}\nlogs = {directory / 'logs'}\n"
            f"plugins = {directory / 'plugins'}\n"
            f"bundled_plugins = {home / 'data/plugins-bundled'}\n"
            f"provisioning = {REPOSITORY / 'observability/grafana/provisioning'}\n"
            f"[server]\nhttp_addr = 127.0.0.1\nhttp_port = {self.port}\n"
            "[auth.anonymous]\nenabled = true\norg_role = Viewer\n"
            "[auth]\ndisable_login_form = true\n"
            "[auth.basic]\nenabled = false\n"
            "[users]\nallow_sign_up = false\nviewers_can_edit = false\ndefault_theme = dark\n"
            "[analytics]\nreporting_enabled = false\ncheck_for_updates = false\n"
            "[plugins]\ncheck_for_updates = false\n"
            "preinstall_disabled = true\npublic_key_retrieval_disabled = true\n"
            "[dashboards]\ndefault_home_dashboard_path = "
            f"{REPOSITORY / 'observability/grafana/dashboards/plant-overview.json'}\n"
            "[log]\nmode = console\nlevel = warn\n"
        )
        environment = {
            **os.environ,
            "PGHOSTPORT": f"127.0.0.1:{postgres_port}",
            "PGDATABASE": "postgres",
            "PGUSER": GRAFANA_ROLE,
            "PGPASSWORD": password,
            "PROMETHEUS_URL": prometheus_url,
            "BLACKSTART_DASHBOARD_PATH": str(REPOSITORY / "observability/grafana/dashboards"),
            "GF_SECURITY_ADMIN_PASSWORD": os.urandom(24).hex(),
        }
        super().__init__(
            [binary, "server", "--homepath", str(home), "--config", str(config)],
            directory / "grafana.log",
            environment,
        )

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"
