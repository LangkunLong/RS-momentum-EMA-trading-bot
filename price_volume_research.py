"""Inspect and run the bounded price/volume recursive-research campaign."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from core.price_volume_agents import (
    CampaignError,
    CampaignBlocked,
    CampaignJournal,
    _write_campaign_report,
    campaign_report,
    run_campaign,
)
from core.price_volume_research import load_existing_data


DEFAULT_DATA_ROOT = Path(
    r"C:\Projects\trading_bot\RS-momentum-EMA-trading-bot\.artifacts\data\development-sp500-v2"
)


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
    inspect_parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)

    run_parser = subparsers.add_parser("run", help="start the one bounded campaign")
    run_parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    run_parser.add_argument("--output", type=Path, required=True)

    resume_parser = subparsers.add_parser("resume", help="resume settled work without redispatch")
    resume_parser.add_argument("--output", type=Path, required=True)

    report_parser = subparsers.add_parser("report", help="rebuild the report from the journal")
    report_parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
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
            report = run_campaign(output, data_root=data_root)
            _json_line(report)
            return 0 if report["status"] == "complete" else 2
        if args.command == "resume":
            output = args.output.resolve()
            data_root = _campaign_data_root(output)
            output = _safe_output(output, data_root=data_root)
            report = run_campaign(output, data_root=data_root)
            _json_line(report)
            return 0 if report["status"] == "complete" else 2
        if args.command == "report":
            output = args.output.resolve()
            data_root = _campaign_data_root(output)
            output = _safe_output(output, data_root=data_root)
            report = campaign_report(output)
            _write_campaign_report(output, report)
            _json_line(report)
            return 0 if report["status"] == "complete" else 2
    except (CampaignError, ValueError, OSError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
