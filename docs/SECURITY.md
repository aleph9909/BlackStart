# Workstation security and authority

BlackStart is a private simulated-plant lab. Keep the workstation and Grafana
viewer on host loopback and grant access through an authenticated SSM or tailnet
SSH tunnel. Every identity with tunnel access can read the lab data and start
bounded experiments or model requests. Grafana's anonymous Viewer and the
workstation are designed for this private access model. Use distinct secrets on
any shared host. Docker access confers host administrative privileges.

| Boundary | Capability |
|---|---|
| Primary simulation owner | Executes its scripted, validated intents using the existing request bridge. Phase 2 owns the final command and safety checks. |
| Compose industrial endpoints | Read-only Phase 3 adapters on an internal network for the edge client. OPC UA and Modbus stay unexposed on the host. |
| Workstation backend | Reads atomic scan files through a read-only mount, fixed history and monitoring queries, and detached experiment state. It can create evidence in its job volume. |
| Investigator SQL login | SELECT on the narrow Phase 9 view only. Role initialization checks grants. Browser history uses fixed tags, bounded UTC windows and a read-only transaction. |
| Grafana SQL login | SELECT on typed history only. Appendix and outbox data remain restricted. |
| AI Investigator | The existing allowlisted, bounded Phase 9 tools. The model receives no shell, free-form SQL, protocol writer, host or infrastructure capability. |
| Phase 10 operator | The independently authenticated local Unix UID and socket, using exact approvals, explicit enablement and the deterministic Phase 10 policy. |

The web service joins the historian and monitoring networks. It has no direct
route on the industrial or broker networks. PostgreSQL's writer and bootstrap
currently reuse the isolated Compose administrator account. The web container
receives the separate view-only login. Keep the writer secret unique for
deployed instances because PostgreSQL remains reachable on the storage network.
The default lab MQTT listener is anonymous on its internal broker network.

The workstation restricts HTTP Host values to loopback names, uses same-origin
requests, requires the dedicated request header and JSON for job creation,
and caps body size, history results, streaming concurrency and job creation.
DNS names used by external authentication gateways require a deliberate
trusted-host configuration. Download URLs use server-issued job UUIDs and
allowlisted filenames. Place only operator-approved files in the read-only
checkpoint and audit mounts. Keep evidence and API-key material in separate
locations. Model credentials live only in the investigator server process.

## Phase 10 export

Run the Phase 10 owner and operator command from their existing trusted local
environment. Use the export command to make a complete SQLite backup. Mount
only the exported directory in the workstation. The SQLite reader opens the copy
in immutable, read-only mode. The original ledger and Unix socket stay local
to their owner. Enablement, expiry, approval, execution, and reconciliation
remain governed by [Phase 10](CONSTRAINED_AI_OPERATIONS.md).

```bash
python -m services.operator_ui.audit \
  artifacts/operations/live/operations.sqlite3 local/audit/operations.sqlite3 \
  --group 10001
```

Make read GID 10001 available to the exporting operator or use an equivalent host
ACL arrangement. The export is published atomically with mode 0440, so the
application's GID needs read permission and traversal permission on the containing
mount. Its displayed authorization mode is the mode recorded in that export.
A newly deployed workstation begins without an operations export and no
authority is enabled by startup.
