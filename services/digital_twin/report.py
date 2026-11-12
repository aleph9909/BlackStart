"""Aligned simulated traces and reproducible comparison artifacts."""

import csv
import hashlib
import json
import shutil
import tempfile
from dataclasses import asdict, dataclass
from html import escape
from pathlib import Path
from uuid import uuid4

from packages.control.equipment import EquipmentState
from services.digital_twin.checkpoint import (
    MODEL_VERSION,
    Checkpoint,
    canonical,
    json_default,
    revision,
)
from services.digital_twin.runner import BranchResult
from services.fault_lab.scenario import identifier
from services.simulator.controlled import ControlledSample

LABEL = "SIMULATED COUNTERFACTUAL — NOT OBSERVED PLANT HISTORY"
MAX_OUTPUT_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class Point:
    start_s: float
    end_s: float
    chws_k: float
    chwr_k: float
    setpoint_k: float
    setpoint_error_k: float
    requested_cooling_w: float
    actual_cooling_w: float
    cumulative_cooling_j: float
    pump_command: float
    flow_kg_s: float
    head_m: float
    differential_pressure_pa: float
    pid_output: float
    final_chiller_command: float
    mode: str
    pump_owner: str
    chiller_owner: str
    pump_state: str
    chiller_state: str
    hard_interlock: bool
    alarms_active: str


def points(result: BranchResult) -> tuple[Point, ...]:
    energy = 0.0
    rows = []
    for sample in result.samples:
        p, c = sample.physical, sample.control
        t = p.transition
        pump, chiller = t.observations.pump, t.observations.chiller
        energy += chiller.cooling_power_w * result.final.simulation.dt_s
        rows.append(
            Point(
                p.start_time_s,
                p.end_time_s,
                t.next_state.supply_temperature_k,
                t.next_state.return_temperature_k,
                c.pid.setpoint,
                t.next_state.supply_temperature_k - c.pid.setpoint,
                chiller.requested_cooling_power_w,
                chiller.cooling_power_w,
                energy,
                c.inputs.pump_command.value,
                pump.water_flow_kg_s,
                pump.head_m,
                pump.differential_pressure_pa,
                c.pid.output,
                c.inputs.chiller_command.value,
                c.request.mode.value,
                c.pump_owner,
                c.chiller_owner,
                c.state.pump.state.value,
                c.state.chiller.state.value,
                c.interlocks.tripped,
                ",".join(a.identity for a in c.alarms if a.active),
            )
        )
    return tuple(rows)


def summary(
    checkpoint: Checkpoint, result: BranchResult, rows: tuple[Point, ...]
) -> dict[str, float | bool | None]:
    dt = checkpoint.scan.simulation.dt_s
    states = (checkpoint.scan.control.chiller.state.value, *(r.chiller_state for r in rows))
    first_trip = next(
        (
            row.start_s
            for i, row in enumerate(rows)
            if states[i] != "FAULTED" and row.chiller_state == "FAULTED"
        ),
        None,
    )
    recovery = False
    cleared = False
    for i, (row, sample) in enumerate(zip(rows, result.samples, strict=True)):
        if (
            states[i] == "FAULTED"
            and not sample.control.request.run
            and sample.control.request.reset
        ):
            cleared = row.chiller_state == "OFF"
        if row.chiller_state == "FAULTED":
            cleared = False
        recovery |= cleared and row.chiller_state == "RUNNING"
    final = rows[-1]
    return {
        "final_chws_k": final.chws_k,
        "peak_chws_k": max(
            checkpoint.scan.physical.supply_temperature_k, *(r.chws_k for r in rows)
        ),
        "final_chwr_k": final.chwr_k,
        "final_setpoint_k": final.setpoint_k,
        "final_setpoint_error_k": final.setpoint_error_k,
        "peak_cooling_w": max(r.actual_cooling_w for r in rows),
        "peak_requested_cooling_w": max(r.requested_cooling_w for r in rows),
        "cooling_energy_j": final.cumulative_cooling_j,
        "minimum_flow_kg_s": min(r.flow_kg_s for r in rows),
        "final_flow_kg_s": final.flow_kg_s,
        "final_head_m": final.head_m,
        "final_dp_pa": final.differential_pressure_pa,
        "final_pid_output": final.pid_output,
        "final_chiller_command": final.final_chiller_command,
        "hard_interlock": any(r.hard_interlock for r in rows),
        "entered_faulted": first_trip is not None,
        "first_trip_s": first_trip,
        "initially_faulted": checkpoint.scan.control.chiller.state == EquipmentState.FAULTED,
        "recovered": recovery,
        "faulted_duration_s": sum(r.chiller_state == "FAULTED" for r in rows) * dt,
        "any_alarm_duration_s": sum(bool(r.alarms_active) for r in rows) * dt,
    }


def trace_digest(samples: tuple[ControlledSample, ...]) -> str:
    digest = hashlib.sha256()
    for sample in samples:
        digest.update(canonical(asdict(sample)) + b"\n")
    return digest.hexdigest()


def _pretty(value: object) -> str:
    return json.dumps(value, default=json_default, sort_keys=True, indent=2, allow_nan=False) + "\n"


def _chart(series: dict[str, tuple[Point, ...]]) -> str:
    colors = (
        "#0670ad",
        "#b54530",
        "#2f7a49",
        "#824795",
        "#8c5400",
        "#007a78",
        "#c23675",
        "#393b72",
    )
    panels = (
        ("CHWS and setpoint (°C)", ("chws_k", "setpoint_k"), -273.15),
        ("Actual cooling (kW)", ("actual_cooling_w",), 0.0),
        ("Pump flow (kg/s)", ("flow_kg_s",), 0.0),
        ("Hard interlock (0 or 1)", ("hard_interlock",), 0.0),
    )
    first = next(iter(series.values()))
    start, end = first[0].start_s, first[-1].end_s
    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="1040" height="848" '
        'viewBox="0 0 1040 848" role="img" aria-label="BlackStart branch comparison">',
        '<rect width="1040" height="848" fill="#fff"/>',
        '<g font-family="sans-serif" font-size="13" fill="#1a2630">',
        f'<text x="64" y="26" font-weight="bold">{LABEL}</text>',
    ]
    for i, (branch, _) in enumerate(series.items()):
        legend_x, legend_y = 64 + (i % 4) * 240, 49 + (i // 4) * 21
        svg.append(
            f'<text x="{legend_x}" y="{legend_y}" fill="{colors[i]}">{escape(branch)}</text>'
        )
    svg.append('<text x="64" y="90">Dashed lines show applied setpoints</text>')
    for i, (title, names, offset) in enumerate(panels):
        top, bottom = 125 + i * 168, 253 + i * 168
        scale = 1000 if names[0] == "actual_cooling_w" else 1
        values = [
            float(getattr(row, field)) / scale + offset
            for rows in series.values()
            for row in rows
            for field in names
        ]
        low, high = min(values), max(values)
        if names[0] == "hard_interlock":
            low, high = 0.0, 1.0
        elif high == low:
            low, high = low - 0.5, high + 0.5
        svg += [
            f'<text x="64" y="{top - 11}">{title}</text>',
            f'<text x="7" y="{top + 5}">{high:.3g}</text>',
            f'<text x="7" y="{bottom}">{low:.3g}</text>',
            f'<path d="M64 {top}V{bottom}H1000" fill="none" stroke="#aab5bf"/>',
        ]
        for color, rows in zip(colors, series.values(), strict=False):
            for field in names:
                held = field != "chws_k"
                coordinates = []
                for row in rows:
                    value = float(getattr(row, field)) / scale + offset
                    y = bottom - (value - low) / (high - low) * (bottom - top)
                    if held:
                        coordinates.append(
                            f"{64 + (row.start_s - start) / (end - start) * 936:.2f},{y:.2f}"
                        )
                    x = 64 + (row.end_s - start) / (end - start) * 936
                    coordinates.append(f"{x:.2f},{y:.2f}")
                dash = ' stroke-dasharray="5 4"' if field == "setpoint_k" else ""
                svg.append(
                    f'<polyline fill="none" stroke="{color}" stroke-width="1.7"{dash} '
                    f'points="{" ".join(coordinates)}"/>'
                )
    svg.append(f'<text x="64" y="791">{start:g} s</text>')
    svg.append(f'<text x="1000" y="791" text-anchor="end">{end:g} s</text>')
    svg.append('<text x="512" y="817" text-anchor="middle">Simulation time</text></g></svg>')
    return "\n".join(svg) + "\n"


def _report(
    checkpoint: Checkpoint,
    experiment_id: str,
    horizon: float,
    results: tuple[BranchResult, ...],
    summaries: dict[str, dict[str, float | bool | None]],
) -> str:
    ids = tuple(summaries)
    base = summaries[ids[0]]
    lines = [
        f"# {experiment_id}",
        "",
        f"**{LABEL}**",
        "",
        f"Checkpoint `{checkpoint.checkpoint_id}` at {checkpoint.scan.time_s:g} s, "
        f"{horizon:g} s forecast, {checkpoint.scan.simulation.dt_s:g} s timestep.",
        f"Fingerprint `{checkpoint.fingerprint}`. Baseline `{ids[0]}`.",
        "",
        "| Metric | " + " | ".join(ids) + " |",
        "| --- | " + " | ".join("---" for _ in ids) + " |",
    ]
    units = (
        ("Final CHWS (°C)", "final_chws_k", 1, -273.15),
        ("Peak CHWS (°C)", "peak_chws_k", 1, -273.15),
        ("Final CHWR (°C)", "final_chwr_k", 1, -273.15),
        ("Peak actual cooling (kW thermal)", "peak_cooling_w", 1000, 0),
        ("Cooling energy (MJ thermal)", "cooling_energy_j", 1_000_000, 0),
        ("Final flow (kg/s)", "final_flow_kg_s", 1, 0),
        ("Hard interlock", "hard_interlock", 1, 0),
        ("First trip (simulation s)", "first_trip_s", 1, 0),
        ("Time FAULTED (s)", "faulted_duration_s", 1, 0),
        ("Any alarm active (s)", "any_alarm_duration_s", 1, 0),
        ("Recovered via STOP/reset/START", "recovered", 1, 0),
    )
    for label, key, divisor, offset in units:
        cells = []
        for name in ids:
            value, baseline = summaries[name][key], base[key]
            if value is None or isinstance(value, bool):
                cells.append("—" if value is None else ("Yes" if value else "No"))
            elif (
                name != ids[0]
                and type(baseline) in (float, int)
                and isinstance(baseline, float | int)
            ):
                cells.append(
                    f"{value / divisor + offset:.3f} ({(value - baseline) / divisor:+.3f})"
                )
            else:
                cells.append(f"{value / divisor + offset:.3f}")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    lines.extend(["", "## Interventions", ""])
    for result in results:
        lines.append(
            f"- `{result.branch.branch_id}` · "
            + (
                canonical([asdict(i) for i in result.branch.interventions]).decode()
                if result.branch.interventions
                else "inherited schedule only"
            )
        )
    lines.extend(
        [
            "",
            "## Interpretation",
            "",
            "Parentheses give the difference from baseline. Temperatures use interval ends. "
            "Setpoints, flows, power and interlock flags apply over each aligned interval. "
            "Peak CHWS includes the checkpoint. Cooling energy sums actual thermal power times dt. "
            "Durations count affected intervals times dt. First trip records entry into FAULTED.",
            "",
            "The illustrative closed-loop hydraulic and thermal model supplies these results. "
            "Plant-specific calibration and electrical consumption are outside its model.",
            "",
            "[Aligned time series](comparison.svg)",
        ]
    )
    return "\n".join(lines) + "\n"


def write_results(
    output: Path,
    experiment_id: str,
    checkpoint: Checkpoint,
    horizon: float,
    results: tuple[BranchResult, ...],
) -> Path:
    identifier(experiment_id)
    if not results:
        raise ValueError("a comparison requires at least one result")
    alignment = tuple((s.physical.start_time_s, s.physical.end_time_s) for s in results[0].samples)
    if (
        not alignment
        or alignment[0][0] != checkpoint.scan.time_s
        or any(
            tuple((s.physical.start_time_s, s.physical.end_time_s) for s in result.samples)
            != alignment
            for result in results[1:]
        )
    ):
        raise ValueError("branch traces are not aligned to the same checkpoint and horizon")
    run_id = str(uuid4())
    output = output / experiment_id
    output.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".twin-", dir=output))
    destination = output / run_id
    try:
        series = {r.branch.branch_id: points(r) for r in results}
        summaries = {
            r.branch.branch_id: summary(checkpoint, r, series[r.branch.branch_id]) for r in results
        }
        baseline = summaries[results[0].branch.branch_id]
        deltas = {
            name: {
                key: value - baseline_value
                for key, value in values.items()
                if not isinstance(value, bool)
                and isinstance(value, float | int)
                and isinstance((baseline_value := baseline[key]), float | int)
                and not isinstance(baseline_value, bool)
            }
            for name, values in summaries.items()
        }
        (stage / "comparison.json").write_text(
            _pretty(
                {
                    "label": LABEL,
                    "schema_version": 1,
                    "branches": summaries,
                    "delta_from_baseline": deltas,
                }
            )
        )
        metadata = []
        with (stage / "comparison.csv").open("w", newline="") as csv_file:
            columns = ["branch_id", *Point.__dataclass_fields__]
            table = csv.DictWriter(csv_file, fieldnames=columns)
            table.writeheader()
            for result in results:
                name = result.branch.branch_id
                table.writerows({"branch_id": name, **asdict(row)} for row in series[name])
                digest = hashlib.sha256()
                with (stage / f"{name}_trace.jsonl").open("wb") as trace:
                    for sample in result.samples:
                        row = canonical(asdict(sample)) + b"\n"
                        digest.update(row)
                        trace.write(row)
                metadata.append(
                    {
                        "branch": asdict(result.branch),
                        "execution_id": result.execution_id,
                        "sample_count": len(result.samples),
                        "trace_sha256": digest.hexdigest(),
                    }
                )
        (stage / "branches.json").write_text(_pretty(metadata))
        (stage / "report.md").write_text(
            _report(checkpoint, experiment_id, horizon, results, summaries)
        )
        (stage / "comparison.svg").write_text(_chart(series))
        (stage / "manifest.json").write_text(
            _pretty(
                {
                    "label": LABEL,
                    "schema_version": 1,
                    "status": "PASS",
                    "experiment_id": experiment_id,
                    "execution_id": run_id,
                    "checkpoint_id": checkpoint.checkpoint_id,
                    "checkpoint_fingerprint": checkpoint.fingerprint,
                    "source_time_s": checkpoint.scan.time_s,
                    "source_revision": checkpoint.source_revision,
                    "execution_revision": revision(),
                    "model_version": MODEL_VERSION,
                    "horizon_s": horizon,
                    "simulation": asdict(checkpoint.scan.simulation),
                    "seed": None if checkpoint.faults is None else checkpoint.faults.seed,
                }
            )
        )
        if sum(p.stat().st_size for p in stage.iterdir()) > MAX_OUTPUT_BYTES:
            raise ValueError("result exceeds 64 MiB output limit")
        stage.rename(destination)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return destination
