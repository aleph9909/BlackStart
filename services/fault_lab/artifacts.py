"""Run-local ledger, traces and engineering report."""

import json
import subprocess
from collections.abc import Iterable
from dataclasses import asdict
from enum import Enum
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from services.fault_lab.assertions import Result
from services.fault_lab.experiment import Experiment


def _enum(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2, default=_enum, allow_nan=False) + "\n")


def _jsonl(path: Path, rows: Iterable[object]) -> None:
    with path.open("w") as stream:
        for row in rows:
            stream.write(json.dumps(row, default=_enum, allow_nan=False) + "\n")


def _revision() -> tuple[str | None, bool | None]:
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        return None, None
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True, capture_output=True, check=True
        ).stdout.strip()
        changes = subprocess.run(
            ["git", "status", "--porcelain"], cwd=root, text=True, capture_output=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None, None
    return commit, bool(changes)


def write(
    directory: Path,
    ex: Experiment,
    scenario: object,
    results: list[Result],
    error: str | None,
) -> bool:
    passed = error is None and bool(results) and all(result.passed for result in results)
    status = "PASS" if passed else "FAIL"
    revision, dirty = _revision()
    try:
        package_version = version("blackstart")
    except PackageNotFoundError:
        package_version = None
    _json(directory / "scenario.json", scenario)
    _json(
        directory / "manifest.json",
        {
            "scenario_id": ex.scenario.scenario_id,
            "experiment_run_id": ex.run_id,
            "seed": ex.seed,
            "dt_s": ex.scenario.config.dt_s,
            "source_run_id": ex.source_run_id,
            "commit": revision,
            "code_version": package_version,
            "dirty_worktree": dirty,
            "status": status,
            "error": error,
            "completed_scans": len(ex.scans),
        },
    )
    _jsonl(directory / "fault_events.jsonl", (asdict(event) for event in ex.events))
    _jsonl(directory / "physical_trace.jsonl", (asdict(scan.sample) for scan in ex.scans))
    _jsonl(
        directory / "reported_trace.jsonl",
        (
            {
                "interval_start_s": scan.sample.physical.start_time_s,
                "temperatures": {name: asdict(value) for name, value in scan.temperatures.items()},
            }
            for scan in ex.scans
        ),
    )
    _jsonl(directory / "observed_trace.jsonl", ex.observations)
    _json(directory / "assertions.json", [asdict(result) for result in results])
    cfg = ex.scenario.config
    lines = [
        f"# {ex.scenario.scenario_id} · {status}",
        "",
        f"Run `{ex.run_id}` used seed {ex.seed} and timestep {cfg.dt_s:g} s.",
        f"Initial CHWS {cfg.initial_supply_temperature_k - 273.15:.2f} °C, "
        f"CHWR {cfg.initial_return_temperature_k - 273.15:.2f} °C, "
        f"external load {cfg.heat_load_w / 1000:.1f} kW.",
        "",
        "## Fault lifecycle",
        "",
    ]
    for event in ex.events:
        sim = event.actual_simulation_time_s
        wall = event.actual_wall_elapsed_s
        time = (
            f"wall {wall:.3f} s, simulation {sim} s"
            if wall is not None
            else f"simulation {sim:g} s"
            if sim is not None
            else "pending"
        )
        lines.append(
            f"- **{event.fault_id}** {event.fault_type.value} on {event.target} "
            f"{event.parameters} · {event.event_type.value} · scheduled "
            f"{event.scheduled_time_s:g} s · {time} · {event.outcome}"
        )
    if not ex.events:
        lines.append("No fault or operator transitions were scheduled.")
    lines += ["", "## Physical, control and safety response", ""]
    if ex.scans:
        last = ex.scans[-1].sample
        t, c = last.physical.transition, last.control
        lines.append(
            f"At {last.physical.end_time_s:g} s, flow was "
            f"{t.observations.pump.water_flow_kg_s:.3f} "
            f"kg/s, CHWS {t.next_state.supply_temperature_k - 273.15:.3f} °C, "
            f"CHWR {t.next_state.return_temperature_k - 273.15:.3f} °C and actual cooling "
            f"{t.observations.chiller.cooling_power_w / 1000:.3f} kW. "
            f"PID output was {c.pid.output:.3f}, CH-01 was {c.state.chiller.state.value}, "
            f"and minimum flow proof was {c.permissives.minimum_flow}."
        )
    else:
        lines.append("No scans completed.")
    lines += [
        "",
        "## Observed telemetry and recovery",
        "",
        f"Network evidence rows {len(ex.observations)}. "
        f"Acquisition run `{ex.source_run_id or 'none'}`.",
    ]
    lines += ["", "## Assertions", ""]
    for result in results:
        label = "PASS" if result.passed else "FAIL"
        lines.append(
            f"- **{label}** {result.check} ({result.fault_id or 'run'}) · {result.evidence}"
        )
    if error is not None:
        lines += ["", f"Execution error · {error}"]
    (directory / "report.md").write_text("\n".join(lines) + "\n")
    return passed
