from __future__ import annotations

import argparse

from services.simulator.runner import SimulationConfig, run_simulation


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the deterministic BlackStart Phase 0 chilled-water simulation."
    )
    parser.add_argument("--steps", type=_positive_int, default=180)
    parser.add_argument("--dt-s", type=float, default=1.0)
    parser.add_argument("--heat-load-kw", type=float, default=300.0)
    parser.add_argument("--print-every", type=_positive_int, default=15)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    config = SimulationConfig(
        steps=args.steps,
        dt_s=args.dt_s,
        heat_load_kw=args.heat_load_kw,
    )
    samples = run_simulation(config)

    print("time_s  heat_kw  command  flow_kg_s  supply_c  return_c  cooling_kw")
    for index, sample in enumerate(samples, start=1):
        if index == 1 or index % args.print_every == 0 or index == len(samples):
            print(
                f"{sample.sim_time_s:6.1f}  "
                f"{sample.heat_load_kw:7.1f}  "
                f"{sample.pump_command:7.3f}  "
                f"{sample.water_flow_kg_s:9.3f}  "
                f"{sample.supply_temperature_c:8.3f}  "
                f"{sample.return_temperature_c:8.3f}  "
                f"{sample.cooling_power_kw:10.3f}"
            )


if __name__ == "__main__":
    main()
