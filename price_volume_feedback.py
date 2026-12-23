"""Prepare, run, or read a bounded development-only price/volume feedback study."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from core.price_volume_agents import CampaignError, canonical_json_bytes
from core.price_volume_feedback import COMPARISONS, PAIRS, PANEL, run_feedback_study
from core.price_volume_feedback_memory import freeze_memory_snapshot
from core.price_volume_feedback_report import feedback_report
from core.price_volume_model import invoke_openrouter, invoke_responses, load_model_approval
from core.price_volume_research import prepare_research_prefix
from price_volume_research import _safe_output


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="make a dedicated development-only data bundle")
    prepare.add_argument("--retrospective-smoke", action="store_true")
    control = commands.add_parser("control", help="run seeded legal-neighbor search without model use")
    run = commands.add_parser("run", help="start or resume the paired study with an approved API worker")
    run.add_argument("--approval", required=True, type=Path)
    for command in (control, run):
        command.add_argument("--pairs", type=int, choices=range(1, PAIRS + 1), default=PAIRS,
                             help="number of paired chains to freeze in the study")
        command.add_argument("--comparison", choices=COMPARISONS, default="diagnostics")
        command.add_argument("--memory-snapshot", type=Path, help="pinned development memory manifest")
    snapshot = commands.add_parser("memory-snapshot", help="freeze explicitly selected development model arms")
    snapshot.add_argument("--source", type=Path, action="append", required=True,
                          help="source model-arm directory, repeat in oldest-to-newest order")
    snapshot.add_argument("--output", type=Path, required=True, help="new snapshot JSON file")
    report = commands.add_parser("report", help="read results or export blind packets without loading market data")
    display = report.add_mutually_exclusive_group()
    display.add_argument("--reviews", type=Path, help="JSON mapping review ID to the four boolean rubric judgments")
    display.add_argument("--review-packets", action="store_true", help="print evidence and pre-execution proposals")
    report.add_argument("--output", required=True, type=Path)
    for name in ("prepare", "control", "run"):
        commands.choices[name].add_argument("--data-root", required=True, type=Path)
        commands.choices[name].add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "prepare":
            output = _safe_output(args.output, data_root=args.data_root)
            prepare_research_prefix(
                args.data_root, output, end=PANEL[1], retrospective_smoke=args.retrospective_smoke,
            )
            result = {"development_bundle": str(output), "cutoff": PANEL[1]}
        elif args.command == "report":
            reviews = json.loads(args.reviews.read_text(encoding="utf-8")) if args.reviews else None
            result, packets = feedback_report(args.output, reviews=reviews)
            if args.review_packets:
                result = packets
        elif args.command == "memory-snapshot":
            result = freeze_memory_snapshot(args.output, args.source)
        else:
            output = _safe_output(args.output, data_root=args.data_root)
            worker = runtime = None
            if args.command == "run":
                approval = load_model_approval(args.approval)
                worker = invoke_openrouter if approval.get("provider") == "openrouter" else invoke_responses
                runtime = {"approval": approval}
            run_feedback_study(
                output, data_root=args.data_root, worker=worker, model_runtime=runtime, pairs=args.pairs,
                comparison=args.comparison, memory_snapshot=args.memory_snapshot,
            )
            result, _ = feedback_report(output)
        sys.stdout.buffer.write(canonical_json_bytes(result))
        return 0
    except (CampaignError, ValueError, OSError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
