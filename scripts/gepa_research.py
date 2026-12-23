"""Run a synthetic GEPA comparison or prepare a bounded OpenRouter experiment."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from core.price_volume_agents import BASELINE_AGENT, PANEL_RANGES, CampaignError, canonical_json_bytes, content_hash
from core.price_volume_gepa import comparison_plan, run_comparison
from core.price_volume_model import load_model_approval
from core.price_volume_research import prepare_research_prefix
from scripts.m1_offline_demo import scripted_worker, write_fixture


def synthetic_worker(agent, request, *, runtime, worker_dir):
    result = scripted_worker(agent, request, runtime=runtime, worker_dir=worker_dir)
    if agent == BASELINE_AGENT and request.get("proposal_index") == 2:
        # Give the offline demo a measurable outer-loop improvement on the M1 fixture.
        result["response"]["changes"] = {"volume_multiplier": 1.75}
        result["response"]["prediction"]["rationale"] = "Test whether a smaller increase avoids screening out entries."
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("synthetic", "plan", "run"):
        command = commands.add_parser(name)
        command.add_argument("--seed", type=int, default=172)
        command.add_argument("--feedback", choices=("aggregate", "enriched"), default="enriched")
        if name != "plan":
            command.add_argument("--output", type=Path, required=True)
        if name != "synthetic":
            command.add_argument("--development", type=Path, required=True)
            command.add_argument("--selection", type=Path, required=True)
            command.add_argument("--approval", type=Path, required=True)
        if name == "run":
            command.add_argument("--approved-plan-sha256", required=True)
    args = parser.parse_args(argv)
    options = {"seed": args.seed, "feedback": args.feedback}
    try:
        if args.command != "plan":
            output = args.output.resolve()
            if output.is_relative_to(Path(__file__).resolve().parents[1]):
                raise ValueError("use an output directory outside the checkout")
        if args.command == "synthetic":
            output.mkdir(parents=True)
            source = output / "synthetic-source"
            write_fixture(source)
            development, selection = output / "development", output / "selection"
            prepare_research_prefix(source, development, end=PANEL_RANGES["development"][1])
            prepare_research_prefix(source, selection, end=PANEL_RANGES["selection"][1])
            result = run_comparison(output / "comparison", development, selection, worker=synthetic_worker, **options)
        else:
            approval = load_model_approval(args.approval)
            if args.command == "plan":
                plan, _ = comparison_plan(args.development, args.selection, approval=approval, **options)
                result = {"plan": plan, "plan_sha256": content_hash(plan)}
            else:
                result = run_comparison(
                    output, args.development, args.selection, approval=approval,
                    approved_plan_sha256=args.approved_plan_sha256, **options,
                )
        sys.stdout.buffer.write(canonical_json_bytes(result))
        return 0
    except (CampaignError, ValueError, OSError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
