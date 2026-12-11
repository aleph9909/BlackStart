# BlackStart deployment and VRTRX handoff

Use one Linux x86-64 EC2 instance for the initial pilot. Start with **2 vCPUs,
4 GiB RAM and a 40 GiB encrypted gp3 EBS volume** for short pilot sessions.
Use 8 GiB RAM when running disposable full-stack labs and a browser on the
same instance. At the accelerated 0.10 s profile, the short native sample
grew at a rate equivalent to roughly 22 GB/day. Use a slower continuous
profile or provision retention and extra storage before running accelerated
for multiple days. These are pilot estimates.
See [Acceptance and measurements](ACCEPTANCE.md).

## Prepare the host

1. Use Ubuntu 24.04 LTS x86-64. Install Docker Engine, Buildx and Docker Compose v2
   from Docker's Ubuntu APT repository. Verify `docker version` and
   `docker compose version`. Compose v2.23.1 or later supports the inline broker config.
   [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
2. Keep security-group ingress closed when using an existing SSM-managed host.
   Use an authenticated private checkout or a repository-scoped read-only deploy key.
   Pin a reviewed commit and record the image/Compose version with deployment evidence.
3. In the repository, create the configuration and private mount directories.
   In `.env`, replace the three blank database password values with distinct
   `openssl rand -hex 24` outputs. Use URL-safe values for Compose's connection URLs.
   Keep `.env` readable by the deployment user only. Set an optional OpenAI API
   key using your host's secret workflow. Server deployments require non-default
   database passwords.

```bash
git clone git@github.com:aleph9909/BlackStart.git
cd BlackStart
git checkout <reviewed-commit>
umask 077
cp .env.example .env
chmod 600 .env
mkdir -p local/checkpoints local/audit
chmod 755 local local/checkpoints local/audit
docker compose config --quiet
docker compose up --build -d
docker compose ps
curl -fsS http://127.0.0.1:8080/api/ready
```

Only the loopback operator interface and Grafana viewer are published by default.
The older standalone observability Compose project has its own database and port
3000. Stop that project's Grafana or choose a different
`BLACKSTART_GRAFANA_PORT` before running both.

| Setting | Purpose |
|---|---|
| `BLACKSTART_UI_PORT` / `BLACKSTART_GRAFANA_PORT` | Host loopback ports, 8080 and 3000 by default. |
| `BLACKSTART_PACE_S` | Positive wall-time sleep per 1 s simulated scan, default 0.10 s. Scan work adds overhead. Around 1 s is a slower continuous pilot profile. |
| `BLACKSTART_DB_PASSWORD` | Historian initializer and existing telemetry writer secret. |
| `BLACKSTART_GRAFANA_DB_PASSWORD` | Separate typed-history-only reader secret. |
| `BLACKSTART_INVESTIGATOR_DB_PASSWORD` | Separate investigator view-only reader secret. |
| `OPENAI_API_KEY` / `BLACKSTART_INVESTIGATOR_MODEL` | Optional server-only provider configuration. Phase 9 supplies the default model. |

The loopback development profile can use built-in disposable defaults on a trusted
single-user machine. When changing a database password for an existing volume,
rotate the database role itself and repeat provisioning for the reader roles. The
plain `POSTGRES_PASSWORD` variable initializes a new volume only.

## Private access

Use IAM-authenticated Session Manager port forwarding. With SSM Agent installed
and the instance managed by SSM, install the Session Manager plugin on the
operator workstation. Use two sessions so the built-in Grafana link resolves
to the expected local port. Limit permission to the target instance and
appropriate session documents. [AWS Session Manager port forwarding](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-sessions-start.html)

```bash
aws ssm start-session --target i-INSTANCE_ID --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["8080"],"localPortNumber":["8080"]}'
aws ssm start-session --target i-INSTANCE_ID --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["3000"],"localPortNumber":["3000"]}'
```

If the host already uses Tailscale, a tailnet-restricted SSH listener and
authorized SSH identity can forward both loopback ports in one session.
Use the configured SSH port and maintain destination restrictions where
supported. Browser access is authenticated by the SSH or SSM transport.
Multi-user hosting requires an authenticating gateway and a separate review.
[Use SSH with Tailscale](https://tailscale.com/kb/1193/tailscale-ssh)

```bash
ssh -N -L 8080:127.0.0.1:8080 -L 3000:127.0.0.1:3000 <user>@<tailnet-host>
```

## Local development and acceptance

For frontend builds use Node 24 and `npm --prefix web ci`, then
`npm --prefix web run build`. For Python development install
`python -m pip install -e ".[dev]"`. Run the API locally with:

```bash
python -m uvicorn services.operator_ui.app:app_from_env --factory --host 127.0.0.1 --port 8080
npm --prefix web run dev
```

Vite proxies `/api` to port 8080. For a native simulator set
`BLACKSTART_LIVE_SNAPSHOT` on the API and pass the same path to
`python -m services.observability.plant --read-only --snapshot <path>`. Configure
`BLACKSTART_INVESTIGATOR_DSN` for the view-only login and
`BLACKSTART_INVESTIGATOR_PROMETHEUS_URL` for the existing Prometheus endpoint.
Use `python -m services.operator_ui.provision` against a disposable history
database with the administrator DSN, the two reader passwords and
`BLACKSTART_STARTER_CHECKPOINT`. Python paths are relative to the repository
root unless explicitly set.

`BLACKSTART_UI_DATA` sets the artifact directory. The native server reads
`BLACKSTART_APPROVED_CHECKPOINTS`, `BLACKSTART_STARTER_CHECKPOINT`,
`BLACKSTART_OPERATIONS_EXPORT` and `BLACKSTART_UI_DIST` for alternate paths.
`BLACKSTART_NATIVE_EXPERIMENTS=1` enables the three catalog entries that need
native disposable services. Run as a non-root user. Install PostgreSQL,
Mosquitto and the pinned monitoring binaries per [Observability](OBSERVABILITY.md).
The CLI provides the same experiments independently via
`python -m services.fault_lab run --scenario <id>`. Use the Compose browser
acceptance script on a disposable project because it restarts services.

## Storage, retention and backup

PostgreSQL is the durable event/outbox boundary. Prometheus has a seven-day and
1 GB block-retention target. Compose rotates service logs at 10 MB across three
files. Grafana state, historian data and experiment artifacts live on separate
named volumes. The snapshot cache is transient evidence of the previous owner
scan. Persist `local/checkpoints` and `local/audit` separately.

Telemetry retention is off until a deployment owner schedules it. Backup the
required historical windows and incident evidence before pruning. The maintenance
SQL accepts a bound in days, deletes at most 10,000 expired events per invocation
along with their acknowledged outbox envelopes, and leaves every pending outbox
record intact. The two deletes are atomic. Keeping envelope and event retention in
the same transaction preserves replay/history compatibility for retained events.
Use the script after verifying backups and monitoring lock timeouts and loss
counters. A later replay of an intentionally expired identity can be ingested again.
The SQL only touches telemetry and MQTT publication records.

```bash
docker compose exec -T postgres psql -U blackstart -d blackstart \
  -v ON_ERROR_STOP=1 -v retention_days=30 < docs/sql/telemetry_retention.sql
```

Choose the day threshold from production-style measurements. Schedule bounded
batches during a quiet period, and monitor `pg_database_size`, volume usage,
outbox pending count/age and `docker stats`. PostgreSQL reuses pruned page space
after vacuuming. Track headroom rather than expecting disk files to shrink.
Archive job directories as a unit so manifests and evidence remain together.

Back up the database with a consistent `pg_dump`, the `work` volume during a
quiescent job window, and the host's approved checkpoints and exported audit
files. Back up the separate trusted owner's ledger with SQLite's backup
mechanism. Keep credentials in a separate protected store. Test restoration
on a fresh project or host.

```bash
docker compose exec -T postgres pg_dump -U blackstart -Fc blackstart > blackstart-history.dump
docker compose stop web
docker compose run --rm --no-deps -T web tar -C /var/lib/blackstart/work -czf - . > blackstart-evidence.tgz
docker compose start web
```

For restoration, start a fresh PostgreSQL volume, restore the dump with
`pg_restore --no-owner --no-privileges` as the PostgreSQL administrator, then
run the Compose bootstrap to recreate and verify login ACLs. Restore evidence
with the web process stopped and use the application UID/GID 10001 for the
restored files. Validate at least one old event, one downloadable experiment
and a new live scan before switching the private tunnel.

## Updates, rollback and shutdown

Capture the current commit, image IDs, and verified backups. Check out the
reviewed revision, run `docker compose config --quiet`, and make sure
the initializer succeeds before starting the new web and telemetry processes.
Run the browser and restart acceptance on a disposable project first. For a
rollback, check out the previous commit and rebuild. If a future migration is
incompatible, restore the matching database backup into a separate project.

```bash
docker compose stop
docker compose start
```

A service restart starts a new primary simulation run from initial conditions.
The historian, persisted outbox, evidence and approved detached checkpoints
survive. Restoring a checkpoint into a detached comparison is a separate
action. Pending MQTT records resume delivery and retain at-least-once semantics.

For a VRTRX pilot, use the existing authorized start/stop and SSM processes.
Set a stop deadline, verify stopped state after the session, and size/monitor
EBS, snapshots and any public IPv4 charges. Stopping EC2 pauses compute charges
while EBS charges persist. Plan OpenAI usage separately.
[AWS EC2 stop/start](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/Stop_Start.html)
