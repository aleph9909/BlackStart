# BlackStart operator workstation

Start the [deployment](DEPLOYMENT.md), then open http://127.0.0.1:8080.
The left navigation opens all eight work areas. The top bar always describes the
primary simulation. Each fault experiment, detached forecast and Phase 10 owner
has its own identity and source of evidence.

![Plant overview rendered in Chromium against the running simulation](screenshots/plant-overview.jpg)

| Work area | What you can inspect or run |
|---|---|
| Plant Overview | Completed scans, measurement quality and observation age. Select equipment or an inventory to open its tags and a historian trend. |
| Controls & Safety | Accepted pending intent, applied controller state, PID terms, final commands, ownership, equipment feedback, permissives, interlocks and alarm history. |
| Process Historian | Select a canonical signal, wall-clock window, acquisition source and optional acquisition-run UUID. Open Grafana for multi-signal timelines and deeper queries. |
| Fault Laboratory | Run a built-in isolated scenario with a deterministic seed and review checks, alarm and equipment transitions, native traces and a downloadable report. |
| Digital Twin | Inspect an approved checkpoint and compare its baseline to a setpoint change, resistance increase or capacity derate. Download CSV and JSON. |
| AI Investigator | Ask a question over a bounded observed window. Review cited telemetry, documentation, modeled comparisons and reported uncertainty. |
| Operations & Approvals | Inspect an exported Phase 10 authorization mode, proposals, eligibility, and audit outcomes. The authorized CLI owns approval, denial and execution. |
| System Health | Inspect real acquisition and pipeline samples. The owner scan feed and the industrial acquisition paths have independent clocks and health. |

## Live observation

The primary owner runs the existing scripted demonstration once, including a
load step, a chiller trip, a reset, an orderly shutdown and a return to continuous
AUTO. The owner atomically publishes a completed scan about twice per wall second.
The interface uses Server-Sent Events and reconnects automatically. A scan older
than four seconds is stale. The same completed interval supplies both temperatures
used for ΔT (return minus supply). The simulation clock advances in simulated
seconds. Tag details indicate interval start, interval end or request acceptance.

Accepted intent describes the validated pending request exposed by the owner.
Applied mode, PID output and final speed or capacity commands come from the
completed controller scan. Flow, differential pressure and delivered cooling
are physical model results. P-101 speed is the applied speed fraction because
the algebraic pump model has no tachometer or speed dynamics.

Process history uses UTC observation timestamps. The chart retains the final
stored observation in each bucket and breaks numeric traces at quality gaps,
acquisition-run boundaries and long sample gaps. In stable subscriptions, a
constant tag may generate few or no new history rows. Grafana provides labeled
held-state views where appropriate. Phase 10 audit evidence belongs to the
separate owner that produced its SQLite ledger.

## Fault scenarios

![Hydraulic restriction trip and resulting feedback rendered in Chromium](screenshots/fault-laboratory.jpg)

The selector describes the validated scenario schedule and checks. Compose enables
the model-only and protocol-only catalog entries. Protocol experiments own their
loopback listeners. The three entries that require disposable PostgreSQL, MQTT or
Grafana remain visible and can run through the native lab or CLI. See
[Fault Laboratory](FAULT_LABORATORY.md) and [Deployment](DEPLOYMENT.md).

Each run persists the scenario, seed, outcomes, physical and reported traces,
fault ledger and any actual network observations. Chart sampling preserves
equipment and alarm transitions. Raw files retain the experiment's full detail.

## Checkpoints and investigation

![Baseline and resistance counterfactual rendered in Chromium](screenshots/digital-twin.jpg)

Bootstrap captures a starter checkpoint from a separate `baseline_normal`
run at 300 simulated seconds. The approved registry also accepts up to seven
operator-supplied Phase 8 JSON checkpoints in `local/checkpoints/`. Use the
owner's documented [capture procedure](DIGITAL_TWIN.md) and publish new files
atomically. The registry shows fingerprint, model version and source revision.
Builds without a Git checkout can report an unavailable source revision.
The twin accepts up to 300 aligned scans per branch. Disturbances span the
requested horizon, and the same checkpoint initializes both branches.

The investigator uses the existing Phase 9 tool budget, citation validator,
dedicated view and authorized forecast registry. It accepts checkpoints without
active or scheduled faults. Configure `OPENAI_API_KEY` and optionally
`BLACKSTART_INVESTIGATOR_MODEL` on the server. Without a key, the rest of the lab
starts normally and the question action is unavailable. Evidence downloads
include the structured report and tool trace. Model narratives require
engineering review even when citations validate.

One browser job runs at a time. The last 15 runs of each type are discoverable
in the UI. Completed artifacts survive service restart. Interrupted jobs are
recorded as interrupted and can be run again. Archive older jobs when the
installation reaches 200 job directories. See [Security](SECURITY.md) for
access boundaries.
