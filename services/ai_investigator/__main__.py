"""Ask questions about BlackStart's observed history and modeled behavior."""

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from services.ai_investigator.agent import investigate
from services.ai_investigator.forecast import Forecasts
from services.ai_investigator.history import PostgresHistory
from services.ai_investigator.knowledge import DEFAULT_DOCS
from services.ai_investigator.models import Window
from services.ai_investigator.provider import ModelError, OpenAIProvider
from services.ai_investigator.tools import Tools


async def _ask(args: argparse.Namespace) -> int:
    end = datetime.fromisoformat(args.end) if args.end else datetime.now(UTC)
    start = datetime.fromisoformat(args.start) if args.start else end - timedelta(minutes=15)
    window = Window(start=start, end=end, source_run_id=args.source_run)
    dsn = os.getenv("BLACKSTART_INVESTIGATOR_DSN")
    tools = Tools(
        window,
        PostgresHistory(dsn) if dsn else None,
        Forecasts(tuple(args.checkpoint)),
        prometheus_url=os.getenv("BLACKSTART_INVESTIGATOR_PROMETHEUS_URL"),
        prometheus_job=os.getenv("BLACKSTART_INVESTIGATOR_PROMETHEUS_JOB", "blackstart-telemetry"),
        docs_root=args.docs,
    )
    provider = OpenAIProvider(model=args.model)
    prior = ""
    code = 0
    try:
        print(f"Observed UTC window [{window.start.isoformat()}, {window.end.isoformat()})")
        print(f"Acquisition run {window.source_run_id or 'unfiltered'}")
        while True:
            if args.command == "ask":
                question = args.question
            else:
                try:
                    question = await asyncio.to_thread(input, "investigator> ")
                except EOFError:
                    break
                if question in {"/quit", "/exit"}:
                    break
                if not question.strip():
                    continue
            outcome = await investigate(
                question,
                provider,
                tools,
                args.output,
                timeout_s=args.timeout,
                prior_context=prior,
            )
            print(f"Investigation record {outcome.directory}")
            if outcome.report is None:
                print(f"Incomplete investigation — {outcome.error}", file=sys.stderr)
                code = 1
            else:
                rendered = (outcome.directory / "report.md").read_text()
                print(rendered)
                prior = (prior + "\n" + question + "\n" + rendered)[-4000:]
                if args.show_evidence:
                    for line in (outcome.directory / "evidence.jsonl").read_text().splitlines():
                        print(json.dumps(json.loads(line), ensure_ascii=False))
                    print((outcome.directory / "tool_calls.jsonl").read_text(), end="")
            if args.command == "ask":
                break
    finally:
        await provider.close()
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("ask", "chat"):
        command = commands.add_parser(name)
        if name == "ask":
            command.add_argument("question")
        command.add_argument("--start", help="observed UTC window start, ISO 8601")
        command.add_argument("--end", help="observed UTC window end, ISO 8601")
        command.add_argument("--source-run", type=UUID)
        command.add_argument("--checkpoint", type=Path, action="append", default=[])
        command.add_argument("--docs", type=Path, default=DEFAULT_DOCS)
        command.add_argument("--model")
        command.add_argument("--timeout", type=float, default=90)
        command.add_argument("--show-evidence", action="store_true")
        command.add_argument("--output", type=Path, default=Path("artifacts/investigator"))
    for name in ("demo", "evaluate", "provider-smoke"):
        command = commands.add_parser(name)
        command.add_argument("--output", type=Path, default=Path("artifacts/investigator"))
        if name == "provider-smoke":
            command.add_argument("--full-stack", action="store_true")
    args = parser.parse_args()
    try:
        match args.command:
            case "ask" | "chat":
                return asyncio.run(_ask(args))
            case "provider-smoke":
                return asyncio.run(_smoke(args.output, full_stack=args.full_stack))
            case "demo" | "evaluate":
                # Operator-owned tests start the disposable simulation. The model loop never imports
                # this module in ask/chat and never receives the test runtime or fault ledger.
                from services.ai_investigator.evaluation import evaluate

                return asyncio.run(evaluate(args.output, all_cases=args.command == "evaluate"))
    except ValidationError:
        print("Invalid investigation options", file=sys.stderr)
    except (ModelError, ValueError, OSError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
    except KeyboardInterrupt:
        return 130
    return 1


async def _smoke(output: Path, *, full_stack: bool) -> int:
    if not os.getenv("OPENAI_API_KEY"):
        print("Real model acceptance not run (OPENAI_API_KEY is absent).")
        return 2
    end = datetime.now(UTC)
    provider = OpenAIProvider()
    try:
        if full_stack:
            return await _full_stack_smoke(output, provider)
        outcome = await investigate(
            "Use list_plant_tags to verify the units and timing of pump.p101.flow. "
            "Cite that retrieved canonical definition in your answer.",
            provider,
            Tools(Window(start=end - timedelta(minutes=5), end=end), None, Forecasts()),
            output,
        )
        print(outcome.directory)
        if outcome.report is None or outcome.report.likely_explanation is None:
            print(outcome.error or "Model did not provide a grounded explanation.", file=sys.stderr)
            return 1
        records = [
            json.loads(line)
            for line in (outcome.directory / "evidence.jsonl").read_text().splitlines()
        ]
        cited = outcome.report.likely_explanation.evidence
        if not any(
            item["evidence_id"] in cited
            and item["kind"] == "canonical_definition"
            and item["data"]["canonical_name"] == "pump.p101.flow"
            and item["data"]["unit"] in outcome.report.likely_explanation.text
            for item in records
        ):
            print("Model failed to cite the requested pump definition and units.", file=sys.stderr)
            return 1
        print("PASS real model tool call and grounded answer")
        return 0
    finally:
        await provider.close()


async def _full_stack_smoke(output: Path, provider: OpenAIProvider) -> int:
    from services.ai_investigator.evaluation import CHILLER, DEMO, TRIP, run_case

    outcome = await run_case(DEMO, output, provider=provider)
    print(outcome.directory)
    assert outcome.report is not None
    cited = {
        key
        for hypothesis in outcome.report.hypotheses
        if hypothesis.assessment == "supported"
        for key in hypothesis.evidence
    }
    if outcome.report.likely_explanation is not None:
        cited.update(outcome.report.likely_explanation.evidence)
    observed = [
        json.loads(line) for line in (outcome.directory / "evidence.jsonl").read_text().splitlines()
    ]
    required = {(TRIP, True), (CHILLER, "FAULTED")}
    grounded = {
        (item["data"]["canonical_name"], item["data"]["value"])
        for item in observed
        if item["evidence_id"] in cited
        and item["kind"] == "observation"
        and item["data"]["quality"] == "GOOD"
    }
    if not required <= grounded:
        print(
            "Model did not cite both the observed hard interlock and FAULTED state.",
            file=sys.stderr,
        )
        return 1
    print("PASS real model historical tool calls and cited physical trip evidence")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
