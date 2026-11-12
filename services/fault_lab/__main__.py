"""Run reproducible physical, measurement, operator and service failure experiments."""

import argparse
import asyncio
import json
import logging
import sys
import traceback
from pathlib import Path

from services.fault_lab import artifacts
from services.fault_lab.assertions import evaluate
from services.fault_lab.experiment import Experiment
from services.fault_lab.scenario import CATALOG, load


def run(name: str, seed: int, output: Path, screenshots: bool = False) -> int:
    scenario, data = load(name)
    if screenshots and scenario.infrastructure != "observability":
        raise ValueError("--screenshots requires observability infrastructure")
    ex = Experiment(scenario, seed)
    directory = output / scenario.scenario_id / ex.run_id
    directory.mkdir(parents=True)
    error = None
    try:
        if scenario.infrastructure == "none":
            for _ in range(scenario.config.steps):
                ex.step()
        else:
            from services.fault_lab.network import NetworkLab

            asyncio.run(
                NetworkLab(ex, directory).run(directory / "grafana" if screenshots else None)
            )
    except KeyboardInterrupt:
        error = "Experiment interrupted"
    except Exception as exc:
        error = "".join(traceback.format_exception(exc))
    finally:
        ex.finish()
    results = [evaluate(ex, assertion) for assertion in scenario.checks]
    passed = artifacts.write(directory, ex, data, results, error)
    print(f"{'PASS' if passed else 'FAIL'} {scenario.scenario_id} · {directory / 'report.md'}")
    for result in results:
        print(f"  {'PASS' if result.passed else 'FAIL'} {result.check} · {result.evidence}")
    if error is not None:
        print(error, file=sys.stderr)
    return 0 if passed else 1


def main() -> int:
    logging.basicConfig(level=logging.CRITICAL)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    description = commands.add_parser("describe")
    description.add_argument("scenario")
    execute = commands.add_parser("run")
    execute.add_argument("--scenario", required=True)
    execute.add_argument("--seed", type=int, default=42)
    execute.add_argument("--output", type=Path, default=Path("artifacts/fault-lab"))
    execute.add_argument("--screenshots", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "list":
            for path in sorted(CATALOG.glob("*.json")):
                scenario, _ = load(str(path))
                print(f"{scenario.scenario_id:30} {scenario.infrastructure}")
        elif args.command == "describe":
            _, data = load(args.scenario)
            print(json.dumps(data, indent=2))
        else:
            return run(args.scenario, args.seed, args.output, args.screenshots)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
