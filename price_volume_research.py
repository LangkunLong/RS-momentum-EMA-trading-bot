"""Inspect and run the bounded price/volume recursive-research campaign."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from core.price_volume_agents import (
    CampaignBlocked,
    CampaignError,
    CampaignJournal,
    PANEL_RANGES,
    _write_campaign_report,
    audit_campaign,
    campaign_lock,
    campaign_report,
    run_campaign,
)
from core.price_volume_model import invoke_openrouter, invoke_responses, load_model_approval
from core.price_volume_research import load_existing_data, prepare_research_prefix


def _json_line(value: object) -> None:
    print(json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False))


def _campaign_data_root(output: Path) -> Path:
    journal = CampaignJournal(output)
    identity = journal.read()[0]["payload"]["identity"]
    return Path(identity["data_root"])


def _safe_output(output: Path, *, data_root: Path) -> Path:
    resolved = output.resolve()
    source_root = Path(__file__).resolve().parent
    for protected in (source_root, data_root.resolve()):
        if resolved == protected or protected in resolved.parents:
            raise CampaignBlocked(f"campaign output must be outside protected source/data path: {protected}")
    return resolved


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fixed price/volume research agent campaign")
    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect_parser = subparsers.add_parser("inspect", help="verify saved inputs and print their identities")
    inspect_parser.add_argument("--data-root", type=Path, required=True)

    prepare_parser = subparsers.add_parser("prepare", help="export the chronological pre-audit bundle")
    prepare_parser.add_argument("--data-root", type=Path, required=True, help="original point-in-time source")
    prepare_parser.add_argument("--output", type=Path, required=True)
    prepare_parser.add_argument("--retrospective-smoke", action="store_true",
                                help="permit full-period curated inputs for engineering evidence")

    run_parser = subparsers.add_parser("run", help="start the one bounded campaign")
    run_parser.add_argument("--data-root", type=Path, required=True, help="pre-audit bundle from prepare")
    run_parser.add_argument("--output", type=Path, required=True)

    resume_parser = subparsers.add_parser("resume", help="resume settled work without redispatch")
    resume_parser.add_argument("--output", type=Path, required=True)

    audit_parser = subparsers.add_parser("audit", help="evaluate an already frozen pair of research policies")
    audit_parser.add_argument("--data-root", type=Path, required=True, help="separately held audit bundle")
    audit_parser.add_argument("--output", type=Path, required=True)

    report_parser = subparsers.add_parser("report", help="rebuild the report from the journal")
    report_parser.add_argument("--output", type=Path, required=True)
    for command in (run_parser, resume_parser, audit_parser):
        command.add_argument("--approval", type=Path, required=True,
                             help="operator-approved API model, token, execution and cost limits")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        model_args = {}
        if getattr(args, "approval", None) is not None:
            approval = load_model_approval(args.approval)
            worker = invoke_openrouter if approval.get("provider") == "openrouter" else invoke_responses
            model_args = {"worker": worker, "runtime": {"approval": approval}}
        if args.command == "prepare":
            output = _safe_output(args.output, data_root=args.data_root)
            prepare_research_prefix(
                args.data_root, output, end=PANEL_RANGES["selection"][1],
                retrospective_smoke=args.retrospective_smoke,
            )
            _json_line({"research_bundle": str(output), "data_cutoff": PANEL_RANGES["selection"][1]})
            return 0
        if args.command == "inspect":
            data = load_existing_data(args.data_root.resolve())
            _json_line(
                {
                    "data_root": str(args.data_root.resolve()),
                    "input_hashes": data["input_hashes"],
                    "price_rows": len(data["bars"]),
                    "membership_events": len(data["membership"]),
                    "first_session": data["sessions"][0],
                    "last_session": data["sessions"][-1],
                    "coverage_warnings": data.get("coverage_warnings", {}),
                }
            )
            return 0
        if args.command == "run":
            data_root = args.data_root.resolve()
            output = _safe_output(args.output, data_root=data_root)
            report = run_campaign(output, data_root=data_root, **model_args)
            _json_line(report)
            return 0 if report["status"] in {"awaiting_audit", "complete"} else 2
        if args.command == "resume":
            output = args.output.resolve()
            data_root = _campaign_data_root(output)
            output = _safe_output(output, data_root=data_root)
            report = run_campaign(output, data_root=data_root, **model_args)
            _json_line(report)
            return 0 if report["status"] in {"awaiting_audit", "complete"} else 2
        if args.command == "audit":
            output = _safe_output(args.output, data_root=args.data_root)
            report = audit_campaign(output, audit_data_root=args.data_root.resolve(), **model_args)
            _json_line(report)
            return 0 if report["status"] == "complete" else 2
        if args.command == "report":
            output = args.output.resolve()
            data_root = _campaign_data_root(output)
            output = _safe_output(output, data_root=data_root)
            with campaign_lock(output):
                report = campaign_report(output)
                _write_campaign_report(output, report)
            _json_line(report)
            return 0 if report["status"] in {"awaiting_audit", "complete"} else 2
    except (CampaignError, ValueError, OSError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
