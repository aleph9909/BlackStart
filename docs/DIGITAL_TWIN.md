# Phase 8 digital twin

A checkpoint is the authoritative state that begins the next controlled scan. The
simulation owner captures it after control, physics, clock advancement, and canonical
publication. The owner can also capture the initialized zero-time boundary. Capture
is synchronous and must be called from the owning orchestration context between scans.
The request bridge reads pending intent and its timestamps under its existing lock.
Pending reset remains a one-shot pulse on the next scan.

## Run it

```bash
python -m services.digital_twin capture --scenario baseline_normal --at-s 400 \
  --output artifacts/twin/checkpoints/plant_0400.json
python -m services.digital_twin inspect --checkpoint artifacts/twin/checkpoints/plant_0400.json
python -m services.digital_twin run --checkpoint artifacts/twin/checkpoints/plant_0400.json \
  --horizon-s 300
python -m services.digital_twin compare --definition examples/twin/setpoint_comparison.json
python -m services.digital_twin demo
```

The named capture scenario comes from the Phase 7 catalog. A bounded JSON scenario file
can also supply the warm-up. Capture times must lie on the configured scan grid. Each
run creates its own results directory and prints its path. Compare resolves the
checkpoint path relative to the definition file and accepts a `--checkpoint` override.
Invalid input or failed acceptance returns a nonzero exit status.

```python
from services.digital_twin.checkpoint import capture_checkpoint, load_checkpoint, save_checkpoint
from services.digital_twin.runner import Branch, run_branches

# Called on the authoritative owner's between-scan boundary.
checkpoint = capture_checkpoint(simulation)
higher = Branch.parse({
    "id": "higher_setpoint",
    "interventions": [{
        "time_s": 450,
        "type": "REQUEST",
        "parameters": {"control.chws.setpoint": 8.0},
    }],
})
baseline, alternative = run_branches(checkpoint, (Branch("baseline", ()), higher), 300)
```

## Checkpoint schema and isolation

| Group | Fields |
| --- | --- |
| Envelope | Schema version 1, controlled-scan model version, checkpoint UUID, source Git revision when available, state fingerprint, envelope checksum |
| Scan and configuration | Exact accumulated clock, completed-scan index, dt, simulation configuration including base heat load, effective pump/loop/chiller and thermal inventory configuration |
| Dynamic physics and proof | CHWS and CHWR inventories, preceding full pump flow/head/pressure observation |
| Controller | PID gains and sample time, pump and chiller equipment states and timers, PID integral and previous PV, mode, previous final pump and chiller commands, alarm condition/active/debounce memory and safety configuration |
| Pending intent | Full `PlantControlRequest`, last acceptance time of each writable field, canonical publication boundary |
| Optional Phase 7 context | Scenario identifier, seed, unfaulted plant configuration, active physical definitions and ordered pending physical/operator definitions |

JSON uses canonical sorted keys, explicit enum values, strict fields and finite
round-trip numeric values. SHA-256 fingerprints the model/schema and state/configuration
payload. A second SHA-256 checksum covers the full envelope including identity and
provenance. These detect accidental change. Compatibility requires schema 1 and the
declared model version. Model evolution that changes continuation requires a compatibility
decision and version update. Captured configuration is restored exactly, including
controller gains, clock and pending intent. Validation enforces full-speed passive
mixing limits for both baseline and effective plant configurations.

Each branch builds an independent plant, controller, clock, request bridge, fault
scheduler and trace. It calls the same synchronous scan used by the industrial service.
Frozen domain values carry across the capture boundary. The forecast API takes only
a checkpoint and declarative interventions. The fork has its own request bridge and
uses `PlantController.step` for final commands and interlocks.

Canonical publication is recomputed after the first restored scan. Exact cloning
requires the authoritative hidden state. OPC UA, Modbus and PostgreSQL observations
can help select a time of interest, while full historical reconstruction requires
state that those observations do not contain. The schema excludes transports, read
caches, live historian identities, event loops and wall-clock service state.

## Interventions and Phase 7 continuation

- `REQUEST` accepts the existing canonical request fields
  `request.run`, `request.reset`, `request.mode`, `control.chws.setpoint`,
  `pump.p101.manual_request` and `chiller.ch01.manual_request`. Fields at a shared
  scan are submitted atomically in declaration order. Repeated branch writes to the
  same field at that scan are rejected. Inherited Phase 7 pulses apply before the
  branch request.
- `LOAD` sets the persistent base `heat_load_w` at the selected scan. A Phase 7
  `HIGH_THERMAL_LOAD` fault adds its disturbance to that base until it clears.
- `PUMP_DEGRADATION`, `HYDRAULIC_RESTRICTION`, `CHILLER_CAPACITY_DERATE` and
  `HIGH_THERMAL_LOAD` use the Phase 7 type, target and parameter contract. New faults
  must affect at least one forecast scan and their end must fall within the horizon.
  Faults on the same target cannot overlap, including inherited intervals.

Times are absolute nominal simulation-grid seconds. Off-grid interventions apply at
the first scan at or beyond the requested time. Faults are active on `[start, end)`
and clear before new activations on that boundary. The trace uses the exact accumulated
clock. Physical faults carry over with their previous effective plant configuration and
pending clears. Clearing restores the appropriate configuration while carrying inventories,
timers and latches forward. A capture from a fault lab uses the owning `Experiment`.
Active and pending sensor faults require measurement and RNG state outside schema 1
and are rejected. Network-infrastructure experiments are also rejected by capture.

The forecast limits are 3,600 seconds, eight branches, 10,000 total scans, 128 branch
interventions, 128 active and pending faults, 1 MiB per input file and 64 MiB per output
bundle. Result directories are published atomically after output validation.

## Evidence and comparison

Each output directory includes the manifest, branch execution IDs and trace digests,
complete per-branch JSONL traces, aligned CSV measurements in SI, JSON metrics and
baseline deltas, an engineering Markdown report and an SVG time-series chart. The first
branch is the baseline. The CSV records explicit start and end times, CHWS/CHWR,
setpoint and error, requested and actual cooling, cumulative thermal energy, hydraulic
conditions, control owners, equipment states and alarms. Cooling energy sums the actual
thermal power times the captured dt. Alarm and fault durations sum held intervals.
First trip records entry into FAULTED, and recovery requires the controller to return
to RUNNING after a valid STOP/reset.

The demo forks a 400 s checkpoint and verifies exact equality with 300 uninterrupted
live scans and a separate-process restoration. It compares baseline, a 1 °C setpoint
increase, and a 30 s hydraulic restriction. It verifies the original fingerprint
before continuing the live plant, and checks that same-scan safety trips and latches the
restricted branch. CI archives the demo alongside Phase 6 and Phase 7 evidence.

All artifacts are labeled as simulated counterfactuals and stay outside live telemetry
history. BlackStart models an illustrative chilled-water loop. Site-specific calibration,
electrical power, COP, operating cost and real-world forecasts are outside the model.

## Phase 9 investigator handoff

An operator provides detached checkpoint files. The investigator validates them and
exposes only approved UUIDs, bounded comparisons and result summaries. The model cannot
request live capture. Fault-ledger checkpoints with active or pending definitions are
excluded from this interface. See [AI_INVESTIGATOR.md](AI_INVESTIGATOR.md).

## Browser integration

The [workstation](OPERATOR_INTERFACE.md#checkpoints-and-investigation) uses a file
registry of approved checkpoints and the same bounded branch executor. Comparisons
export aligned CSV and JSON and preserve the primary owner's autonomy.
