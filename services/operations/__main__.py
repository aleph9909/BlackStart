"""Generate a proposal, or operate the local policy-governed BlackStart simulation."""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from uuid import UUID

from services.operations.proposals import MAX_EXPORT_BYTES, read_bounded


async def _recommend(args: argparse.Namespace) -> int:
    from services.ai_investigator.provider import OpenAIProvider
    from services.operations.proposals import load_investigation, recommend

    investigation = load_investigation(
        args.investigations / str(args.investigation), args.investigation
    )
    provider = OpenAIProvider(model=investigation.model)
    try:
        submission = await recommend(investigation, provider, args.question)
        if submission is None:
            print("The investigation supports no recommendation.")
            return 2
        with args.output.open("x", encoding="utf-8") as output:
            output.write(submission.model_dump_json(indent=2) + "\n")
        print(args.output)
        return 0
    finally:
        await provider.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("artifacts/operations/live"))
    parser.add_argument("--investigations", type=Path, default=Path("artifacts/investigator"))
    commands = parser.add_subparsers(dest="command", required=True)
    simulator = commands.add_parser("serve")
    simulator.add_argument("--opcua-port", type=int, default=4840)
    simulator.add_argument("--modbus-port", type=int, default=1502)
    simulator.add_argument("--pace", type=float, default=0.1)
    recommendation = commands.add_parser("recommend")
    recommendation.add_argument("--investigation", type=UUID, required=True)
    recommendation.add_argument("--output", type=Path, required=True)
    recommendation.add_argument("question")
    commands.add_parser("register").add_argument("proposal", type=Path)
    commands.add_parser("bind-source").add_argument("source_run_id", type=UUID)
    commands.add_parser("demo").add_argument(
        "--output", type=Path, default=Path("artifacts/operations")
    )
    for name in (
        "status",
        "proposals",
        "enable-auto",
        "enable-approved",
        "disable-auto",
        "disable",
    ):
        commands.add_parser(name)
    for name in ("inspect", "approve", "deny", "execute", "audit", "reconcile"):
        command = commands.add_parser(name)
        command.add_argument("--action-id", type=UUID, required=True)
        if name == "approve":
            command.add_argument("--digest", required=True)
        if name == "reconcile":
            command.add_argument("--note", required=True)

    args = parser.parse_args()
    try:
        if args.command == "recommend":
            return asyncio.run(_recommend(args))
        if args.command == "demo":
            from services.operations.demo import demonstrate

            print(asyncio.run(demonstrate(args.output)))
            return 0
        from services.operations.operator import call, serve

        if args.command == "serve":
            asyncio.run(
                serve(args.root, args.investigations, args.opcua_port, args.modbus_port, args.pace)
            )
        else:
            request = {
                key: str(value) if isinstance(value, UUID) else value
                for key, value in vars(args).items()
                if key not in {"root", "investigations", "proposal"}
            }
            if args.command == "register":
                request["submission"] = json.loads(read_bounded(args.proposal, MAX_EXPORT_BYTES))
            print(json.dumps(asyncio.run(call(args.root, request)), indent=2))
        return 0
    except (KeyError, OSError, RuntimeError, TimeoutError, ValueError) as exc:
        print(f"Operations request failed: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
