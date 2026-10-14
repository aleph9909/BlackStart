from __future__ import annotations

import argparse
import math

from packages.control import BoundedProportionalController
from packages.domain import ChillerCommand, PumpCommand
from services.simulator.controlled import print_controlled_samples, run_controlled_simulation
from services.simulator.runner import SimulationConfig, run_simulation
from services.simulator.scenarios import acceptance_schedule


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the deterministic BlackStart plant and Phase 2 controls.",
        epilog="Rows show interval end time, end temperatures, and equipment observations "
        "used over the preceding interval.",
    )
    duration = parser.add_mutually_exclusive_group()
    duration.add_argument("--steps", type=_positive_int, default=None)
    duration.add_argument("--duration-s", type=float, help="positive integer multiple of --dt-s")
    parser.add_argument("--dt-s", type=float, default=1.0)
    parser.add_argument("--heat-load-kw", type=float, help="fixed-input load (default: 300)")
    parser.add_argument("--pump-command", type=float, help="fixed-input pump speed (default: 0.8)")
    parser.add_argument("--chiller-command", type=float, help="fixed-input capacity (default: 0.6)")
    parser.add_argument(
        "--scenario",
        choices=("constant", "acceptance", "controls"),
        default="constant",
        help="acceptance: Phase 1 input experiment; controls: Phase 2 sequence/PID/interlock demo",
    )
    parser.add_argument(
        "--demo-proportional",
        action="store_true",
        help="use the retained Phase 0 controller for chiller capacity only",
    )
    parser.add_argument("--print-every", type=_positive_int, default=15)
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.scenario == "controls":
            incompatible = [
                flag
                for flag, value in (
                    ("--heat-load-kw", args.heat_load_kw),
                    ("--pump-command", args.pump_command),
                    ("--chiller-command", args.chiller_command),
                )
                if value is not None
            ]
            if incompatible:
                raise ValueError(
                    "controls scenario owns its scripted load/control inputs; incompatible: "
                    + ", ".join(incompatible)
                )
        steps = (
            args.steps if args.steps is not None else (1230 if args.scenario == "controls" else 240)
        )
        duration_s = args.duration_s
        if args.scenario == "controls" and args.steps is None and duration_s is None:
            duration_s = 1230.0
        if duration_s is not None:
            if not math.isfinite(args.dt_s) or args.dt_s <= 0.0:
                raise ValueError("dt_s must be finite and greater than zero")
            ratio = duration_s / args.dt_s
            if not math.isfinite(ratio) or ratio <= 0.0:
                raise ValueError("duration_s must be finite and greater than zero")
            steps = round(ratio)
            if steps <= 0 or not math.isclose(ratio, steps, rel_tol=0.0, abs_tol=1e-9):
                raise ValueError("duration_s must be an integer multiple of dt_s")
        if args.scenario != "constant" and args.demo_proportional:
            raise ValueError(f"{args.scenario} scenario cannot use the demo controller")
        config = SimulationConfig(
            steps=steps,
            dt_s=args.dt_s,
            heat_load_w=(300.0 if args.heat_load_kw is None else args.heat_load_kw) * 1_000.0,
            pump_command=PumpCommand(0.8 if args.pump_command is None else args.pump_command),
            chiller_command=ChillerCommand(
                0.6 if args.chiller_command is None else args.chiller_command
            ),
        )
        if args.scenario == "controls":
            controlled = run_controlled_simulation(config)
            print_controlled_samples(controlled, args.print_every)
            return
        samples = run_simulation(
            config,
            controller=BoundedProportionalController() if args.demo_proportional else None,
            input_schedule=acceptance_schedule() if args.scenario == "acceptance" else None,
        )
    except ValueError as error:
        parser.error(str(error))

    print(
        "time_s  heat_kw  pump_u  chiller_u  flow_kg_s  head_m  dp_kpa  "
        "supply_c  return_c  requested_kw  cooling_kw"
    )
    for index, sample in enumerate(samples, start=1):
        transition = sample.transition
        inputs, observations, state = (
            transition.inputs,
            transition.observations,
            transition.next_state,
        )
        changed = (
            args.scenario == "acceptance"
            and index > 1
            and inputs != samples[index - 2].transition.inputs
        )
        if index == 1 or changed or index % args.print_every == 0 or index == len(samples):
            print(
                f"{sample.end_time_s:6.1f}  {inputs.heat_load_w / 1_000:7.1f}  "
                f"{inputs.pump_command.value:6.3f}  {inputs.chiller_command.value:9.3f}  "
                f"{observations.pump.water_flow_kg_s:9.3f}  {observations.pump.head_m:6.2f}  "
                f"{observations.pump.differential_pressure_pa / 1_000:6.2f}  "
                f"{state.supply_temperature_k - 273.15:8.3f}  "
                f"{state.return_temperature_k - 273.15:8.3f}  "
                f"{observations.chiller.requested_cooling_power_w / 1_000:12.3f}  "
                f"{observations.chiller.cooling_power_w / 1_000:10.3f}"
            )


if __name__ == "__main__":
    main()
