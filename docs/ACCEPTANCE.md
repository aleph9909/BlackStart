# Phase 11 acceptance

The audit started from main `065b39b1814804642c2104611d7f5d8199c88990`.
Phase 10 PR #11 was merged and there were no open pull requests. The existing
README and phase references were stale. The initial local baseline passed 635
tests and skipped 42 with missing native infrastructure or Unix sockets. With native
PostgreSQL and Mosquitto available, the final local suite passed 677 tests and skipped
four cases requiring Grafana or Unix sockets.

| Check | Evidence |
|---|---|
| Python and frontend build | Ruff, strict mypy and the TypeScript/Vite production build passed. |
| Workstation API | Contract tests exercised owner-feed staleness/recovery, job persistence, readonly audit, unknown route rejection, approved checkpoints, the physical restriction trip and detached twin comparisons. |
| Deterministic investigator | Tests ran the existing scripted provider through allowlisted dispatch, a validated evidence reference and artifact downloads. A provider key was not used for acceptance. |
| Chromium with real services | Live overview, control tags, PostgreSQL history, fault execution/download/FAULTED trace, the twin comparison, AI-disabled state, audit view, Prometheus metrics and the 390 px layout passed. Browser screenshots are in [Operator Interface](OPERATOR_INTERFACE.md). |
| Local service interruption | Paused the actual owner, observed a stale snapshot through the API and resumed the same simulation identity. PostgreSQL and MQTT continued after recovery. |
| History ACL and retention | Issued real SQL through the dedicated investigator login and verified denied table creation, history writes and outbox reads with default read-only mode explicitly disabled. Independent review repeated database provisioning, checked bad-quality bucketing and verified preservation of pending outbox items during retention. |
| Compose | Docker Compose validated the service definition. The managed executor denies Unix socket creation, so it cannot run a local Docker daemon or Grafana's native backend plugins. The [Compose acceptance job](https://github.com/aleph9909/BlackStart/actions/runs/48880472844/job/150320369781) passed startup, Chromium, new owner identity, preservation of history and artifacts across container restart, and historian ACL checks. |

## Representative native measurement

The benchmark used the 0.10 s wall pacing target with real OPC UA and
Modbus, PostgreSQL 17.12, Mosquitto 2.0.21 and Prometheus 3.13.5 on the Linux
x86-64 executor. A Chromium session had just run the overview, historian,
one hydraulic fault and one twin comparison. The following 60.06-second
interval measured continuous acquisition after owner interruption and recovery.

| Metric | Beginning | End | Change |
|---|---:|---:|---:|
| Stored observations | 831 | 8,323 | +7,492 |
| Acknowledged outbox rows | 798 | 8,299 | +7,501 |
| Pending outbox rows | 33 | 24 | −9 |
| Logical PostgreSQL database size | 10,090,163 B | 25,523,891 B | +15,433,728 B |

In this sample acquisition averaged 125 observations/s, and PostgreSQL grew
by about 14.7 MiB/minute before retention. Sustaining that rate would add
roughly 22 GB per day. Steady-state ramps, batching, sample rate, source quality
and WAL/checkpoint patterns affect real disk use. Measure an overnight profile
before setting a retention period or treating the short run as a forecast.

| Process | CPU seconds in sample, rounded | End RSS |
|---|---:|---:|
| Primary plant | 2 | 96 MiB |
| Telemetry | 12 | 60 MiB |
| Workstation API | <1 | 75 MiB |
| Prometheus | <1 | 94 MiB |
| Mosquitto | <1 | 6 MiB |
| PostgreSQL supervisor | <1 | 19 MiB |

RSS is a per-process sample and can double-count shared mappings. PostgreSQL
worker CPU and RSS, WAL growth, Chrome, Grafana and container/image overhead
are outside this sample. Plant and telemetry used about 0.23 CPU cores
combined over the minute. The deployment sizing remains a pilot estimate.

For a Docker host, use `docker compose ps`, `docker stats --no-stream`
and `SELECT pg_database_size(current_database())` over two measured UTC
instants. Record pacing, active jobs, rows, pending outbox and elapsed seconds.
Use [the maintenance runbook](DEPLOYMENT.md#storage-retention-and-backup) to
manage observed growth.
