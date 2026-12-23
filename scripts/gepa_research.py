"""Prepare, run, or review a bounded multi-generation researcher comparison."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.price_volume_agents import CampaignError, canonical_json_bytes, content_hash
from core.price_volume_gepa import Episode, SearchBudget, comparison_plan, prepare_comparison, run_comparison
from core.price_volume_gepa_review import holdout_plan, hypothesis_review, run_holdout
from core.price_volume_model import load_model_approval
from core.price_volume_research import prepare_research_prefix
from scripts.m1_offline_demo import scripted_worker, write_fixture


def synthetic_worker(agent, request, *, runtime, worker_dir):
    """Script competing prompt lineages on the existing deterministic market fixture."""
    result = scripted_worker(agent, request, runtime=runtime, worker_dir=worker_dir)
    response = result["response"]
    notes = agent["research_notes"]
    if request["phase"] == "self_revision":
        branch = notes.split()[0] if notes else ("h1" if request["generation"] % 2 else "h2")
        depth = int(notes.split()[1]) + 1 if notes else 1
        response["research_notes"] = f"{branch} {depth} Test shorter exits when gains fade after a breakout."
    else:
        panel = request["panel_id"]
        slot = request["proposal_index"]
        test_exit = notes and (notes.split()[0] in panel or int(notes.split()[1]) > 1) and slot == 1
        response["changes"] = {"exit_sessions": 5} if test_exit else {"volume_multiplier": (2, 1.75)[slot - 1]}
        response["prediction"]["rationale"] = (
            "Earlier exits could preserve gains after the signal." if test_exit else
            "A higher volume threshold could screen weak breakouts. "
            "An unchanged trade count would contradict this explanation."
        )
    return result


def _campaign_options(parser, *, execute):
    parser.add_argument("--approval", required=True, type=Path)
    if execute:
        parser.add_argument("--approved-plan-sha256", required=True)
        parser.add_argument("--output", required=True, type=Path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("--source", required=True, type=Path)
    prepare.add_argument("--output", required=True, type=Path)
    prepare.add_argument("--retrospective-smoke", action="store_true")
    for name in ("synthetic", "plan", "run"):
        command = commands.add_parser(name)
        command.add_argument("--seed", type=int, default=172)
        command.add_argument("--feedback", choices=("aggregate", "enriched"), default="enriched")
        command.add_argument("--gepa-reflection", choices=("reflective", "m1"), default="reflective")
        command.add_argument("--generations", type=int, default=2)
        command.add_argument("--mutations", type=int, default=2)
        command.add_argument("--dispatch-interval-seconds", type=int, default=0)
        if name == "synthetic":
            command.add_argument("--output", required=True, type=Path)
        else:
            command.add_argument("--data-root", required=True, type=Path)
            _campaign_options(command, execute=name == "run")
    for name in ("holdout-plan", "holdout-run"):
        command = commands.add_parser(name)
        command.add_argument("--search", required=True, type=Path)
        command.add_argument("--episode", required=True, action="append", nargs=3,
                             metavar=("START", "END", "PREFIX"))
        _campaign_options(command, execute=name == "holdout-run")
    review = commands.add_parser("review")
    review.add_argument("--output", required=True, type=Path, help="existing search or independent evaluation")
    review.add_argument("--reviews", type=Path, help="score a completed set of independent rubric judgments")

    args = parser.parse_args(argv)
    try:
        if args.command in ("prepare", "synthetic", "run", "holdout-run"):
            output = args.output.resolve()
            if output.is_relative_to(Path(__file__).resolve().parents[1]):
                raise ValueError("use an output directory outside the checkout")
        if args.command == "prepare":
            prepare_comparison(args.source, output, retrospective_smoke=args.retrospective_smoke)
            result = {"prepared": str(output)}
        elif args.command == "review":
            votes = args.reviews and json.loads(args.reviews.read_text(encoding="utf-8"))
            result = hypothesis_review(args.output, votes)
        elif args.command.startswith("holdout-"):
            approval = load_model_approval(args.approval, comparison=True)
            inputs = [(Episode(f"holdout-{i}", start, end), Path(root))
                      for i, (start, end, root) in enumerate(args.episode, 1)]
            if args.command == "holdout-plan":
                plan, _, _ = holdout_plan(args.search, inputs, approval=approval)
                result = {"plan": plan, "plan_sha256": content_hash(plan)}
            else:
                result = run_holdout(output, args.search, inputs, approval=approval,
                                     approved_plan_sha256=args.approved_plan_sha256)
        else:
            options = {"seed": args.seed, "feedback": args.feedback, "reflection": args.gepa_reflection,
                       "budget": SearchBudget(args.generations, args.mutations),
                       "dispatch_interval_seconds": args.dispatch_interval_seconds}
            if args.command == "synthetic":
                output.mkdir(parents=True)
                source, data_root = output / "synthetic-source", output / "search-input"
                write_fixture(source)
                prepare_comparison(source, data_root)
                result = run_comparison(output / "comparison", data_root, worker=synthetic_worker, **options)
                unseen = Episode("holdout-1", "2023-01-03", "2023-12-29")
                prefix = output / "independent-input"
                prepare_research_prefix(source, prefix, end=unseen.end)
                result["independent_evaluation"] = run_holdout(
                    output / "independent", output / "comparison", [(unseen, prefix)], worker=synthetic_worker,
                )
            else:
                approval = load_model_approval(args.approval, comparison=True)
                if args.command == "plan":
                    plan, _ = comparison_plan(args.data_root, approval=approval, **options)
                    result = {"plan": plan, "plan_sha256": content_hash(plan)}
                else:
                    result = run_comparison(output, args.data_root, approval=approval,
                                            approved_plan_sha256=args.approved_plan_sha256, **options)
        sys.stdout.buffer.write(canonical_json_bytes(result))
        return 0
    except (CampaignError, ValueError, OSError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
