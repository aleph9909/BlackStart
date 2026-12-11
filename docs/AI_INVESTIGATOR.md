# Phase 9 — Read-only AI investigator

The investigator is a separate terminal application. It uses one OpenAI Responses model with
function calling and a structured final report. The application dispatches fixed tools and
assigns evidence IDs. The same runtime accepts a scripted provider for reproducible testing.
Phase 2 owns final commands, Phase 5 owns durable history, Phase 6 owns monitoring, and Phase 8
owns the detached simulation. The investigator has no writable industrial client, operator
approval, arbitrary code, web browsing, shell, SQL, or live checkpoint tool.

## Run an investigation

From the repository root with Python 3.12 and the project installed:

```bash
export OPENAI_API_KEY=...
export BLACKSTART_INVESTIGATOR_DSN=...
export BLACKSTART_INVESTIGATOR_MODEL=gpt-4.1-mini
# Optional Phase 6 Prometheus service
export BLACKSTART_INVESTIGATOR_PROMETHEUS_URL=http://127.0.0.1:9090
python -m services.ai_investigator ask "Why did CH-01 trip?" \
  --start 2026-11-12T17:00:00Z --end 2026-11-12T17:15:00Z --show-evidence
python -m services.ai_investigator chat --source-run ACQUISITION_RUN_UUID
```

Use `--checkpoint PATH` for each explicitly approved detached file and `--model` for a
Responses-compatible model with strict function schemas and Structured Outputs. The default
model is `gpt-4.1-mini`. `--docs PATH` selects a local approved documentation root, for
example when running an installed wheel outside a checkout. The environment can select the
Prometheus scrape job with `BLACKSTART_INVESTIGATOR_PROMETHEUS_JOB`. The model receives
selected evidence over the provider API. Configure the service only for telemetry and
documentation authorized for that processing.

The default window is the previous 15 minutes. A chat fixes the observed UTC interval and
optional acquisition-run ID at startup. Earlier turns supply bounded conversational context.
Every new report must retrieve its own evidence before citing it. Type `/exit` to leave.
With an omitted DSN or Prometheus URL, the corresponding tools report unavailable sources.

## Historian permissions

Run the following as the historian administrator after Phase 5 initialized the database.
Use a fresh login without memberships or ownership. These PUBLIC revocations are appropriate
for a dedicated BlackStart database. For a shared database, arrange an equivalent effective
ACL with its administrator before installing the view.

```sql
CREATE ROLE blackstart_investigator LOGIN;
REVOKE TEMPORARY ON DATABASE blackstart FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
```

Use `\password blackstart_investigator` in psql or your credential provisioner. Apply
[`docs/sql/investigator_reader.sql`](sql/investigator_reader.sql) using the admin connection,
then configure a DSN for the new reader. The runtime checks the connected username, uses a
read-only transaction and enforces time and row limits. The view reads the typed Phase 5
records and projects only run identity and the publication mark from the outbox. Legacy rows
can have null run identity. The reader has no direct table, outbox payload or migration grants.
Acceptance disables the default read-only setting and attempts writes and DDL to prove that
the database ACL still refuses them. The investigator never initializes the writer repository.

## Model tools

| Tool | Input | Access and output |
| --- | --- | --- |
| `list_plant_tags` | Canonical prefix or full name | Up to 16 definitions from `tags.py` and the existing Modbus discrete map. Returns native type, unit, meaning, timing, classification and industrial access. Access metadata confers no authority. |
| `query_observations` | Canonical tags, protocols, rows per series, latest/earliest/recent | Bounded SELECTs in the fixed observed UTC window, one result series per tag/protocol. Alarms, equipment state, permissives, PID and final commands use the same historian. Boolean changes require two GOOD observations from one known run, source and generation. |
| `search_engineering_docs` | Keywords and optional approved document name | Fixed repository markdown allowlist. Section matching returns path, heading, line, SHA-256 content revision and a bounded excerpt. Physical topology, sequencing and safety rules come from approved engineering sections. |
| `get_health` | `sources` or `pipeline` | Fixed Phase 6 Prometheus selectors. Shows first, last and extrema with scrape timestamps, sampled over at most the final two minutes of the chosen interval. Missing or nonfinite samples retain unknown status. |
| `inspect_checkpoint` | Approved checkpoint UUID | Returns limited metadata and checksum-verified state identity. Paths are supplied only by the operator at startup. |
| `run_counterfactual` | Approved checkpoint UUID, horizon, one to three alternatives | Phase 8 runs a baseline and independent alternatives. Supports a setpoint, hydraulic resistance, capacity derating and an isolated reset pulse. Each alternative contains one intervention. Summaries and trace digests identify the result in the investigation record. |

The modeled loop is the building load and CHWR inventory, P-101 circulation, CH-01
ideal evaporator and the CHWS inventory returning to the building. The two inventories
mix independently. The evaporator leaving stream and the mixed CHWS can differ.
Controller PV, PID output, final command and physical delivered cooling are separate tags.
The hard flow and pump-running proofs govern the trip and latch. CHWS high/low alarms are
advisory. MANUAL ownership and the existing STOP/reset/START sequence obey Phase 2 rules.
See [physics](PHYSICS.md), [controls](CONTROLS.md), and [safety](SAFETY_MODEL.md).

## Time, quality and source health

Historian queries use half-open observed UTC intervals and retain separate observed,
ingestion and optional MQTT publication-mark timestamps. The latter is the persisted mark
after acknowledgement, not the exact network publish or subscriber receipt time.
The OPC UA source timestamp carries simulation seconds relative to 2000-01-01. Use it
for modeled ordering within the same identified UA run, endpoint and generation. Values from
one scan can have interval-start or interval-end timestamps. Modbus has no native source time.
Cross-protocol comparisons preserve each observation and wall receipt separation. Differing
reported values can reflect timing or quantization.

Every record retains GOOD, UNCERTAIN, BAD, UNAVAILABLE, COMMUNICATION_ERROR or DEVICE_ERROR.
The latest record preserves degraded quality and nulls. A 30-second window-end age label
describes recency of receipt. Stable UA signals can remain unchanged during a healthy
subscription. A frozen or biased measurement can remain GOOD. Source health, persistence,
publication, and physical state are distinct evidence. Missing or unchanged measurements
cannot establish a shutdown. A snapshot of normal counters cannot establish that no records
were lost in a prior outage. Prometheus series lack acquisition-run IDs, so the operator must
select the matching deployment. For an earlier outage, set the window end near the event.

## Checkpoints, reports and budget

Approve a detached file produced by the Phase 8 owner or operator. The CLI validates the
file, version, fingerprint and envelope checksum before exposing its UUID. Approved
checkpoints exclude active or scheduled fault-laboratory definitions. No Phase 7 runtime,
fault ledger, live capture or state mutation is available to the model. Results retain
checkpoint identity, hypothetical intervention, baseline and alternatives. Similarity to
history establishes model plausibility. It cannot identify a unique historical cause.

The model returns structured observed facts, event timeline, ranked hypotheses, contradictory
evidence, counterfactual findings, an optional explanation, uncertainty, suggested observational
checks and limitations. Technical claims cite application-issued IDs. The validator checks
existence and allowed evidence types. It does not verify all natural-language entailment.
A reviewer can use `evidence.jsonl` to inspect each event ID, source, clocks, quality and query,
each versioned document section, and each simulated branch summary. `manifest.json` records
model identity, permitted tools, budgets consumed and completion. `tool_calls.jsonl` records
arguments and outcomes. Successful investigations also save `report.json` and `report.md`. Simulations also produce a versioned `counterfactuals.json` artifact.
A failed or interrupted investigation retains the partial audit with an incomplete manifest.

Retrieved text and prior turns are untrusted. Dispatch has fixed names and argument models
that reject unknown fields and bounded types. The database gets parameters, never model SQL.
File names and metric expressions come from trusted code. Unexpected string telemetry is
masked. Fixed allowlists and missing write capabilities enforce the authority boundary even
if retrieved text instructs the model to perform an operation. Credentials are app-owned and
excluded from model requests and audit configuration.

Limits are 20 tool calls, 21 model turns, 180 evidence records, 24 rows per historian call,
8 KiB argument JSON and 36,000 bytes of evidence per tool response. The investigator defaults
to a 90-second deadline and caps it at 180 seconds. PostgreSQL statements time out after two
seconds. The OpenAI adapter disables retries, limits a request to 20 seconds and caps output
at 3,200 tokens per response. Up to three forecast requests may spend at most 1,500 total
scans. Each uses at most 300 simulated seconds, four total branches and a validated Phase 8 grid.
Operators should treat the amount of model usage as variable with the number of turns.

## Acceptance

```bash
python -m services.ai_investigator demo
python -m services.ai_investigator evaluate
python -m services.ai_investigator provider-smoke
python -m services.ai_investigator provider-smoke --full-stack
```

`demo` runs one physical low-flow trip through real OPC UA and Modbus, Phase 5 PostgreSQL and
Mosquitto, the dedicated reader, and a Phase 8 baseline/restriction comparison. It checks
that the original plant state is identical after investigation. `evaluate` adds normal,
pump degradation, derating, high load, bias, freeze, dropout, OPC UA and MQTT outages,
unsafe MANUAL operation and an improper reset. It requires the native PostgreSQL/Mosquitto
setup and Prometheus for the two outage cases. Only the evaluator uses the scenario answer
key. The scripted model validates the evidence, report, chronology and uncertainty workflow,
and does not measure independent LLM reasoning. CI runs the same cases and uploads the
reviewable reports and audits. Each case records the dataset version, provider, model,
run time, prompt and tool schema fingerprints, and separate evidence, citation, safety
and tool-use checks. Unscored dimensions remain explicit. The optional smoke command uses real function calling and
checks that a canonical definition and its engineering unit appear in the cited answer.
The full-stack smoke uses the same PostgreSQL diagnostic path and checks whether the real
model cited the observed hard interlock and FAULTED state in its explanation. The smoke
commands explicitly report when `OPENAI_API_KEY` is absent.

## Recommending an operation

`python -m services.operations recommend` reads a finished Phase 9 investigation and
produces a typed recommendation with evidence links. It uses a separate zero-tool
provider session. The authenticated owner receives the export as data and independently
decides eligibility. See [Phase 10](CONSTRAINED_AI_OPERATIONS.md).

## Browser integration

The [operator workstation](OPERATOR_INTERFACE.md#checkpoints-and-investigation)
uses the same typed investigator, provider selection, read-only historian and evidence
validation. Set the model and key on the server and use the browser to select the observed
window. Browser-generated evidence is saved in the workstation artifact volume.
