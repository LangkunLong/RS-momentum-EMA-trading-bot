"""Run a preregistered simulation on newly arriving market observations."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import httpx

from core.price_volume_agents import CampaignError, canonical_json_bytes
from core.price_volume_model import invoke_openrouter, load_model_approval
from core.price_volume_shadow import (
    _utc,
    prepare_trial,
    propose_trial,
    record_observation,
    register_trial,
    settle_trial,
    shadow_report,
    shadow_request,
)
from core.shadow_alpaca_data import FINALIZATION_DELAY, alpaca_market_client, bootstrap, observation
from price_volume_research import _safe_output


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for action, description in (
        ("prepare", "seal saved evidence and a forward window for A0"),
        ("register", "freeze an operator's prediction before the first session opens"),
    ):
        saved = actions.add_parser(action, help=description)
        saved.add_argument("--plan", required=True, type=Path)
        saved.add_argument("--warmup", required=True, type=Path)
        saved.add_argument("--previous", type=Path)
    observe = actions.add_parser("observe", help="record the next closed session")
    observe.add_argument("--observation", required=True, type=Path)
    for action, description in (
        ("prepare-alpaca", "capture a fixed-cohort IEX warmup and seal the window for A0"),
        ("start-alpaca", "capture an IEX warmup and register an operator's prediction"),
    ):
        start = actions.add_parser(action, help=description)
        start.add_argument("--plan", required=True, type=Path, help="trial settings without the exchange calendar")
        start.add_argument("--symbols", nargs="+", required=True, help="fixed equities, excluding SPY")
        start.add_argument("--previous", type=Path)
    propose = actions.add_parser("propose", help="submit one proposal request to a separately approved OpenRouter route")
    propose.add_argument("--approval", required=True, type=Path)
    actions.add_parser("request", help="inspect the exact A0 proposal request offline")
    collect = actions.add_parser("collect-alpaca", help="collect the next finalized IEX session if it is available")
    collect.add_argument("--settle", action="store_true", help="simulate once the final session is recorded")
    actions.add_parser("settle", help="simulate the complete preregistered window")
    actions.add_parser("report", help="read the immutable plan and current results")
    for action in actions.choices.values():
        action.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)

    try:
        if args.action in ("prepare", "register"):
            output = _safe_output(args.output, data_root=args.warmup)
            setup = prepare_trial if args.action == "prepare" else register_trial
            result = setup(
                output, plan=json.loads(args.plan.read_text(encoding="utf-8")),
                warmup=json.loads(args.warmup.read_text(encoding="utf-8")), previous=args.previous,
            )
        elif args.action == "observe":
            result = record_observation(args.output, observation=json.loads(args.observation.read_text(encoding="utf-8")))
        elif args.action in ("prepare-alpaca", "start-alpaca"):
            output = _safe_output(args.output, data_root=args.plan)
            if output.exists() and any(output.iterdir()):
                raise ValueError("Alpaca registration requires a new study directory")
            plan = json.loads(args.plan.read_text(encoding="utf-8"))
            if not isinstance(plan, dict) or "sessions" in plan:
                raise ValueError("the Alpaca preregistration takes its dates from the exchange calendar")
            with alpaca_market_client() as client:
                warmup, sessions = bootstrap(client, ["SPY", *args.symbols], datetime.now(timezone.utc))
            warmup["captured_at"] = datetime.now(timezone.utc).isoformat()
            setup = prepare_trial if args.action == "prepare-alpaca" else register_trial
            result = setup(output, plan={**plan, "sessions": sessions}, warmup=warmup, previous=args.previous)
        elif args.action == "propose":
            approval = load_model_approval(args.approval)
            if approval.get("provider") != "openrouter":
                raise ValueError("use a separately approved OpenRouter route for the forward proposal")
            result = propose_trial(args.output, worker=invoke_openrouter, runtime={"approval": approval})
        elif args.action == "request":
            result = shadow_request(args.output)
        elif args.action == "collect-alpaca":
            result = shadow_report(args.output)
            next_session = result["next_session"]
            now = datetime.now(timezone.utc)
            if next_session and now >= _utc(next_session["close"]) + FINALIZATION_DELAY:
                with alpaca_market_client() as client:
                    observed = observation(client, result, now)
                result = record_observation(args.output, observation=observed)
            if args.settle and result["status"] == "ready_to_settle":
                result = settle_trial(args.output)
            elif result["next_session"]:
                result["next_capture_not_before"] = (
                    _utc(result["next_session"]["close"]) + FINALIZATION_DELAY
                ).isoformat()
        elif args.action == "settle":
            result = settle_trial(args.output)
        else:
            result = shadow_report(args.output)
        sys.stdout.buffer.write(canonical_json_bytes(result))
    except (CampaignError, ValueError, OSError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2
    except httpx.HTTPStatusError as exc:
        print(f"blocked: Alpaca read returned HTTP {exc.response.status_code}", file=sys.stderr)
        return 2
    except httpx.RequestError as exc:
        print(f"blocked: Alpaca read failed ({type(exc).__name__})", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
