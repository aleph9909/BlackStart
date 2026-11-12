"""Capture authoritative checkpoints and evaluate bounded hypothetical futures."""

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

from services.digital_twin.checkpoint import (
    capture_checkpoint,
    json_default,
    load_checkpoint,
    read_json,
    save_checkpoint,
)
from services.digital_twin.demo import demonstrate
from services.digital_twin.report import write_results
from services.digital_twin.runner import Branch, run_branch, run_branches
from services.fault_lab.experiment import Experiment
from services.fault_lab.scenario import Scenario, fields, identifier, load, number

OUTPUT = Path("artifacts/twin/results")
MAX_CAPTURE_SCANS = 10_000


def _capture(name: str, at_s: float, output: Path, seed: int) -> None:
    path = Path(name)
    scenario = Scenario.parse(read_json(path)) if path.suffix == ".json" else load(name)[0]
    if scenario.infrastructure != "none":
        raise ValueError("capture requires a deterministic scenario without network infrastructure")
    if not math.isfinite(at_s) or at_s < 0:
        raise ValueError("capture time must be finite and nonnegative")
    ratio = at_s / scenario.config.dt_s
    if not math.isfinite(ratio) or ratio > min(MAX_CAPTURE_SCANS, scenario.config.steps):
        raise ValueError("capture exceeds the scenario or 10000-scan warm-up limit")
    scans = round(ratio)
    if not math.isclose(ratio, scans, rel_tol=0, abs_tol=1e-9):
        raise ValueError("capture time must be on a completed scan boundary")
    experiment = Experiment(scenario, seed)
    for _ in range(scans):
        experiment.step()
    checkpoint = capture_checkpoint(experiment)
    save_checkpoint(checkpoint, output)
    print(output)


def _compare(definition: Path, output: Path, override: Path | None) -> Path:
    source = fields(
        read_json(definition), {"experiment_id", "checkpoint", "horizon_s", "branches"}, set()
    )
    path, branches = source["checkpoint"], source["branches"]
    if not isinstance(path, str) or not isinstance(branches, list) or not 1 <= len(branches) <= 8:
        raise ValueError("comparison requires a checkpoint path and 1 to 8 branches")
    checkpoint = load_checkpoint(override or definition.parent / path)
    experiment_id = identifier(source["experiment_id"])
    horizon = number(source["horizon_s"])
    specs = tuple(Branch.parse(branch) for branch in branches)
    return write_results(
        output, experiment_id, checkpoint, horizon, run_branches(checkpoint, specs, horizon)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture")
    capture.add_argument("--scenario", default="baseline_normal")
    capture.add_argument("--at-s", type=float, required=True)
    capture.add_argument("--output", type=Path, required=True)
    capture.add_argument("--seed", type=int, default=42)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--checkpoint", type=Path, required=True)
    single = commands.add_parser("run")
    single.add_argument("--checkpoint", type=Path, required=True)
    single.add_argument("--horizon-s", type=float, required=True)
    single.add_argument("--branch", type=Path, help="JSON branch definition, defaults to baseline")
    single.add_argument("--output", type=Path, default=OUTPUT)
    compare = commands.add_parser("compare")
    compare.add_argument("--definition", type=Path, required=True)
    compare.add_argument("--checkpoint", type=Path, help="override the definition's checkpoint")
    compare.add_argument("--output", type=Path, default=OUTPUT)
    demo = commands.add_parser("demo")
    demo.add_argument("--output", type=Path, default=Path("artifacts/twin"))
    args = parser.parse_args()
    try:
        match args.command:
            case "capture":
                _capture(args.scenario, args.at_s, args.output, args.seed)
            case "inspect":
                print(
                    json.dumps(
                        load_checkpoint(args.checkpoint).document(),
                        default=json_default,
                        sort_keys=True,
                        indent=2,
                    )
                )
            case "run":
                checkpoint = load_checkpoint(args.checkpoint)
                branch = (
                    Branch("baseline", ())
                    if args.branch is None
                    else Branch.parse(read_json(args.branch))
                )
                result = run_branch(checkpoint, branch, args.horizon_s)
                print(
                    write_results(
                        args.output, branch.branch_id, checkpoint, args.horizon_s, (result,)
                    )
                )
            case "compare":
                print(_compare(args.definition, args.output, args.checkpoint))
            case "demo":
                print(f"PASS {demonstrate(args.output)}")
    except subprocess.CalledProcessError as exc:
        print(f"FAIL cross-process replay ({exc.returncode})\n{exc.stderr}", file=sys.stderr)
        return 1
    except (ValueError, TypeError, OSError, RuntimeError, ArithmeticError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
