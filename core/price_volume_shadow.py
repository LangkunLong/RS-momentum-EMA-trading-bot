"""A preregistered, forward-only simulation cycle using the frozen M1 evaluator."""

from __future__ import annotations

import random
import re
from collections.abc import Callable
from copy import deepcopy
from datetime import date, datetime, timezone
from math import isfinite
from pathlib import Path
from typing import Any

import pandas as pd

import core.price_volume_agents as m1
from core.price_volume_diagnostics import DIAGNOSTIC_VERSION, diagnostic_delta, project_receipt
from core.price_volume_feedback import DETAIL_PRIORITY, EVIDENCE_GUIDANCE, _request_size
from core.price_volume_model import _openrouter_schema, invoke_openrouter
from core.price_volume_research import PolicySpec, research_utility

SHADOW_VERSION = 2
WARMUP_MIN = 200
WARMUP_MAX = 260
FORWARD_MAX = 20
SYMBOL_MAX = 21  # SPY plus the approved fixed cohort
MIN_CLOSED_TRADES = 1
FIELDS = ("open", "high", "low", "close", "volume")


def _utc(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamps must be timezone-aware ISO strings")
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware ISO strings")
    return result.astimezone(timezone.utc)


def _now(clock: datetime | None) -> datetime:
    return datetime.now(timezone.utc) if clock is None else _utc(clock.isoformat())


def _date(value: object) -> str:
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("session dates must use YYYY-MM-DD")
    return value


def _source_hashes() -> dict[str, str]:
    return m1._campaign_source_hashes() | {
        name: m1.file_hash(Path(__file__).with_name(name))
        for name in ("price_volume_shadow.py", "price_volume_diagnostics.py", "price_volume_feedback.py",
                     "shadow_alpaca_data.py")
    }


def _normalize_bars(bars: object) -> list[dict[str, Any]]:
    if not isinstance(bars, list):
        raise ValueError("session bars must be a list")
    result = {}
    for bar in bars:
        if not isinstance(bar, dict) or set(bar) != {"ticker", *FIELDS}:
            raise ValueError("each bar requires a ticker and exact OHLCV fields")
        ticker = bar["ticker"]
        if not isinstance(ticker, str) or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}", ticker) or ticker in result:
            raise ValueError("invalid or duplicate ticker in session bars")
        if any(type(bar[key]) not in (int, float) or not isfinite(bar[key]) or bar[key] <= 0 for key in FIELDS):
            raise ValueError(f"invalid or missing OHLCV values for {ticker}")
        if not bar["low"] <= min(bar["open"], bar["close"]) <= max(bar["open"], bar["close"]) <= bar["high"]:
            raise ValueError(f"inconsistent OHLC for {ticker}")
        result[ticker] = {"ticker": ticker, **{key: float(bar[key]) for key in FIELDS}}
    return [result[ticker] for ticker in sorted(result)]


def _calendar(raw: object) -> list[dict[str, str]]:
    if not isinstance(raw, list) or not 2 <= len(raw) <= FORWARD_MAX:
        raise ValueError(f"register 2 to {FORWARD_MAX} forward market sessions")
    sessions = []
    for session in raw:
        if not isinstance(session, dict) or set(session) != {"date", "open", "close"}:
            raise ValueError("each session requires date, open, and close")
        day = _date(session["date"])
        start, end = _utc(session["open"]), _utc(session["close"])
        if start >= end or start.date().isoformat() != day or end.date().isoformat() != day:
            raise ValueError("session open and close must be ordered on its session date")
        sessions.append({"date": day, "open": start.isoformat(), "close": end.isoformat()})
    dates = [session["date"] for session in sessions]
    if dates != sorted(set(dates)):
        raise ValueError("forward sessions must be unique and in chronological order")
    return sessions


def _warmup(raw: dict[str, Any], registered_at: datetime, before: str) -> tuple[list[dict[str, Any]], list[str]]:
    captured = _utc(raw.get("captured_at"))
    if captured > registered_at:
        raise ValueError("warmup capture timestamp is after registration")
    observations = raw.get("observations")
    if not isinstance(observations, list) or not WARMUP_MIN <= len(observations) <= WARMUP_MAX:
        raise ValueError(f"warmup requires {WARMUP_MIN} to {WARMUP_MAX} complete sessions")
    if any(not isinstance(item, dict) or set(item) != {"date", "bars"} for item in observations):
        raise ValueError("warmup observations require date and bars")
    normalized = [
        {"date": _date(item["date"]), "bars": _normalize_bars(item["bars"])}
        for item in observations
    ]
    dates = [item["date"] for item in normalized]
    if dates != sorted(set(dates)) or dates[-1] >= before or dates[-1] > captured.date().isoformat():
        raise ValueError("warmup dates must be sorted, unique, captured, and earlier than the trial")
    symbols = [bar["ticker"] for bar in normalized[0]["bars"]]
    if "SPY" not in symbols or not 2 <= len(symbols) <= SYMBOL_MAX:
        raise ValueError("warmup requires SPY and a fixed cohort of 1 to 20 equities")
    if any([bar["ticker"] for bar in item["bars"]] != symbols for item in normalized):
        raise ValueError("the same complete symbol cohort is required on every warmup session")
    return normalized, symbols


def _open(output: Path) -> tuple[m1.CampaignJournal, dict[str, Any]]:
    journal = m1.CampaignJournal(output)
    identity = journal.read("campaign_started")[0]["payload"]["identity"]
    if identity.get("kind") != "price_volume_shadow" or identity.get("version") != SHADOW_VERSION:
        raise ValueError("output is not a supported forward shadow trial")
    registered = journal.read("shadow_registered")
    return journal, identity | (registered[0]["payload"] if registered else {})


def _search_control(
    incumbent: PolicySpec, candidate: PolicySpec, seed: int, *, alternative_entry: bool,
) -> dict[str, object]:
    fields = m1.policy_primitive(incumbent)
    candidate_fields = m1.policy_primitive(candidate)
    grammar = m1.ENTRY_GRAMMAR if alternative_entry else m1.STRATEGY_GRAMMAR
    options = [
        {**fields, key: value}
        for key, values in grammar.items()
        for value in values
        if value != getattr(incumbent, key) and {**fields, key: value} != candidate_fields
    ]
    return random.Random(seed).choice(options)


def _proposal_context(
    history: list[dict[str, Any]], sessions: list[dict[str, str]], symbols: list[str], source: str,
    prior: dict[str, Any] | None, *, alternative_entry: bool,
) -> dict[str, Any]:
    incumbent = PolicySpec()
    spy = [next(bar["close"] for bar in item["bars"] if bar["ticker"] == "SPY") for item in history]
    feedback = prior["feedback"] if prior else None
    fields = {
        "phase": "sequential_research",
        "panel_id": "forward_shadow",
        "panel_start": sessions[0]["date"],
        "panel_end": sessions[-1]["date"],
        "sessions": sessions,
        "allowed_parent_policy_hashes": [m1.policy_hash(incumbent)],
        "evidence_ids": ["warmup", *([feedback["evidence_id"]] if feedback else [])],
        "hypothesis_contract": m1.HYPOTHESIS_CONTRACT,
        "test_rationale_guidance": EVIDENCE_GUIDANCE,
        "warmup_sha256": m1.content_hash(history),
        "evaluation_packet": {
            "p0_policy": m1.policy_primitive(incumbent),
            "allowed_changes": m1.STRATEGY_GRAMMAR,
            "source": source,
            "symbols": symbols,
            "warmup_through": history[-1]["date"],
            "warmup_sessions": len(history),
            "spy_above_200_session_sma": spy[-1] > sum(spy[-200:]) / 200,
            "spy_return_prior_equal_length_window": spy[-1] / spy[-1 - len(sessions)] - 1,
            "minimum_closed_trades_per_policy_and_scenario": MIN_CLOSED_TRADES,
            "cost_scenarios": ["base", "stress"],
        },
        "sequential_feedback": None if feedback is None else {
            key: feedback[key] for key in (
                "evidence_id", "window", "candidate", "candidate_sha256", "prediction",
                "hypothesis_outcome", "market_context",
            )
        },
    }
    if alternative_entry:
        fields["experiment_contract"] = m1.ENTRY_PROPOSAL_CONTRACT
        fields["evaluation_packet"]["allowed_changes"] = m1.ENTRY_GRAMMAR
        fields["evaluation_packet"]["entry_rule_guidance"] = m1.ENTRY_RULE_GUIDANCE
    if prior is not None:
        _add_prior_diagnostics(fields, prior)
    request = m1._context(fields)
    if _request_size(request) > m1.MAX_REQUEST_BYTES:
        raise m1.CampaignBlocked("required forward feedback exceeds the frozen request envelope")
    return request


def _add_prior_diagnostics(fields: dict[str, Any], prior: dict[str, Any]) -> None:
    packs = {arm: prior["diagnostics"][arm] for arm in ("candidate", "incumbent")}
    packet = {
        "version": DIAGNOSTIC_VERSION,
        "evidence_id": prior["feedback"]["evidence_id"],
        "policy_diagnostics": {
            arm: {
                scenario: {key: value for key, value in values.items() if key != "details"}
                for scenario, values in scenarios.items()
            }
            for arm, scenarios in packs.items()
        },
        "candidate_minus_p0": prior["feedback"]["comparison"]["candidate"],
        "omitted_details": [f"{arm}/{name}" for arm in packs for name in DETAIL_PRIORITY],
    }
    fields["diagnostics"] = packet
    # Keep base and stress together when a detail block fits the M1 envelope.
    for arm, scenarios in packs.items():
        for name in DETAIL_PRIORITY:
            summaries = packet["policy_diagnostics"][arm]
            omitted = packet["omitted_details"]
            label = f"{arm}/{name}"
            for scenario, values in scenarios.items():
                summaries[scenario].setdefault("details", {})[name] = values["details"][name]
            omitted.remove(label)
            if _request_size(m1._context(fields)) > m1.MAX_REQUEST_BYTES:
                for summary in summaries.values():
                    del summary["details"][name]
                    if not summary["details"]:
                        del summary["details"]
                omitted.append(label)


def _prepare_identity(
    plan: dict[str, Any],
    warmup: dict[str, Any],
    previous: Path | None,
    prepared_at: datetime,
) -> dict[str, Any]:
    sessions = _calendar(plan.get("sessions"))
    if prepared_at >= _utc(sessions[0]["open"]):
        raise ValueError("register the prediction before the first session opens")
    history, symbols = _warmup(warmup, prepared_at, sessions[0]["date"])
    source = warmup.get("source")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("warmup source and feed identity are required")
    seed = plan.get("search_seed")
    if type(seed) is not int:
        raise ValueError("register an integer search seed")
    alternative_entry = plan.get("alternative_entry", False)
    if type(alternative_entry) is not bool:
        raise ValueError("alternative_entry must be a JSON boolean")
    prior_result = None
    if previous is not None:
        prior_journal, prior = _open(previous)
        events = prior_journal.read("shadow_feedback")
        if not events or prior["sessions"][-1]["date"] >= sessions[0]["date"]:
            raise ValueError("a follow-up requires settled feedback from an earlier window")
        if prior["symbols"] != symbols or prior["source"] != source:
            raise ValueError("a follow-up must retain the previous trial's cohort and source")
        forward = [event["payload"] for event in prior_journal.read("shadow_observation")]
        if any(_utc(item["recorded_at"]) > prepared_at for item in forward):
            raise ValueError("previous evidence was recorded after the follow-up preparation time")
        prior_result = events[0]["payload"]
        _verify_settled_feedback(prior_journal, prior, forward, prior_result)

    return {
        "kind": "price_volume_shadow",
        "version": SHADOW_VERSION,
        "source_hashes": _source_hashes(),
        "prepared_at": prepared_at.isoformat(),
        "source": source,
        "captured_at": _utc(warmup["captured_at"]).isoformat(),
        "symbols": symbols,
        "sessions": sessions,
        "warmup": history,
        "context": _proposal_context(history, sessions, symbols, source, prior_result, alternative_entry=alternative_entry),
        "prior_feedback": prior_result["feedback"] if prior_result is not None else None,
        "incumbent": m1.policy_primitive(PolicySpec()),
        "search_seed": seed,
        "minimum_closed_trades": MIN_CLOSED_TRADES,
    }


def _registration(trial: dict[str, Any], proposal: object, registered_at: datetime) -> dict[str, Any]:
    if not _utc(trial["prepared_at"]) <= registered_at < _utc(trial["sessions"][0]["open"]):
        raise ValueError("register the prediction after preparation and before the first session opens")
    incumbent = PolicySpec(**trial["incumbent"])
    candidate = m1.validate_strategy_proposal(proposal, context=trial["context"], parent_policy=incumbent)
    feedback = trial["prior_feedback"]
    if feedback is not None and m1.policy_hash(candidate) == feedback["candidate_sha256"]:
        raise ValueError("a follow-up must test a different candidate from its predecessor")
    return {
        "registered_at": registered_at.isoformat(),
        "proposal": proposal,
        "candidate": m1.policy_primitive(candidate),
        "search": _search_control(
            incumbent, candidate, trial["search_seed"],
            alternative_entry=trial["context"].get("experiment_contract") == m1.ENTRY_PROPOSAL_CONTRACT,
        ),
    }


def register_trial(
    output: Path, *, plan: dict[str, Any], warmup: dict[str, Any], previous: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Freeze an operator's proposal without model inference."""
    identity = _prepare_identity(plan, warmup, previous, _now(now))
    request = identity["context"]
    proposal = {
        "parent_policy_hash": request["allowed_parent_policy_hashes"][0],
        "context_sha256": request["context_sha256"],
        "changes": plan.get("change"),
        "prediction": plan.get("prediction"),
        "evidence_ids": plan.get("evidence_ids"),
    }
    registration = _registration(identity, proposal, _now(now))
    with m1.campaign_lock(output):
        m1.CampaignJournal(output, create_identity=identity | registration)
    return shadow_report(output)


def prepare_trial(
    output: Path, *, plan: dict[str, Any], warmup: dict[str, Any], previous: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Seal the available evidence and prospective window before A0 proposes a change."""
    identity = _prepare_identity(plan, warmup, previous, _now(now))
    with m1.campaign_lock(output):
        m1.CampaignJournal(output, create_identity=identity)
    return shadow_report(output)


def propose_trial(
    output: Path, *, worker: Callable[..., dict[str, Any]], runtime: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Use the frozen M1 researcher to register at most one model proposal for this window."""
    with m1.campaign_lock(output):
        journal, trial = _open(output)
        if "registered_at" in trial:
            return shadow_report(output)
        if not _utc(trial["prepared_at"]) <= _now(now) < _utc(trial["sessions"][0]["open"]):
            raise ValueError("propose after preparation and before the first session opens")
        if trial["source_hashes"] != _source_hashes():
            raise ValueError("propose from the prepared M1 and shadow source versions")
        request = trial["context"]
        settings = m1._campaign_runtime(Path(__file__).resolve().parents[1], worker, runtime)
        if worker is invoke_openrouter:
            envelope = len(m1.canonical_json_bytes({
                "agent": m1.BASELINE_AGENT, "request": request, "schema": _openrouter_schema(request),
            })) + 1024
            if envelope > settings["approval"]["input_tokens_per_call"]:
                raise m1.CampaignBlocked("forward request and schema exceed the approved input reservation")
        worker_identity = m1._runtime_identity(settings)
        events = journal.read("shadow_researcher")
        if events and events[0]["payload"] != worker_identity:
            raise m1.CampaignBlocked("the prepared proposal dispatch uses a different worker configuration")
        if not events:
            journal.append("shadow_researcher", worker_identity)
        result = m1._dispatch_once(
            journal, call_id="shadow:proposal", agent=deepcopy(m1.BASELINE_AGENT),
            request=deepcopy(request), runtime=settings, worker=worker,
        )
        if result.get("status") != "complete":
            raise m1.CampaignBlocked("the M1 researcher did not return a complete proposal")
        journal.append("shadow_registered", _registration(trial, result.get("response"), _now(now)))
    return shadow_report(output)


def record_observation(
    output: Path, *, observation: dict[str, Any], now: datetime | None = None,
) -> dict[str, Any]:
    """Append a complete closed session, or log its missing cohort coverage for retry."""
    recorded_at = _now(now)
    day = _date(observation.get("date"))
    with m1.campaign_lock(output):
        journal, trial = _open(output)
        if "registered_at" not in trial:
            raise ValueError("register a proposal before recording observations")
        if observation.get("source") != trial["source"]:
            raise ValueError("record observations from the registered source and feed")
        sessions = {session["date"]: session for session in trial["sessions"]}
        if day not in sessions or recorded_at < _utc(sessions[day]["close"]):
            raise ValueError("record only registered sessions after their market close")
        bars = _normalize_bars(observation.get("bars"))
        seen = {row["ticker"] for row in bars}
        expected = set(trial["symbols"])
        if seen - expected:
            raise ValueError("session bars contain a symbol outside the frozen cohort")
        committed = {event["payload"]["date"]: event["payload"] for event in journal.read("shadow_observation")}
        if day in committed:
            if bars != committed[day]["bars"]:
                raise ValueError("a recorded session cannot be replaced")
        else:
            if day != next((session for session in sessions if session not in committed), None):
                raise ValueError("record the earliest missing session before continuing")
            observed = {
                "date": day,
                "recorded_at": recorded_at.isoformat(),
                "seconds_after_close": (recorded_at - _utc(sessions[day]["close"])).total_seconds(),
            }
            if seen != expected:
                journal.append("shadow_gap", {**observed, "missing_symbols": sorted(expected - seen)})
            else:
                journal.append("shadow_observation", {**observed, "bars": bars})
    return shadow_report(output)


def _evaluation_data(trial: dict[str, Any], forward: list[dict[str, Any]]) -> dict[str, Any]:
    market = trial["warmup"] + forward
    sessions = tuple(item["date"] for item in market)
    return {
        "sessions": sessions,
        "bars": pd.DataFrame(
            {"date": item["date"], **bar, "bar_valid": True} for item in market for bar in item["bars"]
        ),
        "membership": pd.DataFrame(
            {"effective_date": sessions[0], "ticker": ticker, "member": 1}
            for ticker in trial["symbols"] if ticker != "SPY"
        ),
        "identity_map": [],
        "metadata": {"non_tradable_reference_symbols": ("SPY",)},
        "input_hashes": {"trial": m1.content_hash(trial), "forward_observations": m1.content_hash(forward)},
    }


def _verify_settled_feedback(
    journal: m1.CampaignJournal, trial: dict[str, Any],
    forward: list[dict[str, Any]], payload: dict[str, Any],
) -> None:
    """Check that saved evidence still points to the six receipts from this window."""
    feedback = payload["feedback"]
    data = _evaluation_data(trial, forward)
    window = [session["date"] for session in trial["sessions"]]
    evidence_fields = {key: value for key, value in feedback.items() if key != "evidence_id"}
    if (
        [item["date"] for item in forward] != window
        or feedback["window"] != [window[0], window[-1]]
        or feedback["trial_sha256"] != data["input_hashes"]["trial"]
        or feedback["observation_sha256"] != data["input_hashes"]["forward_observations"]
        or feedback["evidence_id"] != f"shadow:{m1.content_hash(evidence_fields)}"
        or feedback["candidate"] != trial["candidate"]
        or feedback["candidate_sha256"] != m1.policy_hash(PolicySpec(**trial["candidate"]))
    ):
        raise m1.CampaignBlocked("settled shadow feedback does not match its trial or observations")
    for arm in ("incumbent", "candidate", "search"):
        for scenario in ("base", "stress"):
            event_id = f"{arm}:{scenario}"
            rows = journal.find("policy_evaluated", "event_id", event_id)
            if len(rows) != 1:
                raise m1.CampaignBlocked(f"expected one saved shadow receipt for {event_id}")
            receipt = rows[0]["payload"]["result"]
            if (
                receipt["input_hashes"] != data["input_hashes"]
                or receipt["policy"] != trial[arm]
                or receipt["scenario"]["scenario_id"] != scenario
                or [receipt["start"], receipt["end"]] != feedback["window"]
                or m1.content_hash(receipt) != feedback["receipts"][arm][scenario]
                or project_receipt(receipt, receipt_id=event_id, data=data) != payload["diagnostics"][arm][scenario]
            ):
                raise m1.CampaignBlocked(f"settled shadow receipt or diagnostics changed for {event_id}")


def settle_trial(output: Path) -> dict[str, Any]:
    """Evaluate the three frozen policies on the sealed forward observations."""
    with m1.campaign_lock(output):
        journal, trial = _open(output)
        if "registered_at" not in trial:
            raise ValueError("register a proposal before settlement")
        if trial["source_hashes"] != _source_hashes():
            raise ValueError("settle from the registered evaluator and shadow source versions")
        forward = [event["payload"] for event in journal.read("shadow_observation")]
        if [item["date"] for item in forward] != [item["date"] for item in trial["sessions"]]:
            raise ValueError("the full forward window has not been recorded")
        settled = journal.read("shadow_feedback")
        if settled:
            _verify_settled_feedback(journal, trial, forward, settled[0]["payload"])
            return shadow_report(output)
        data = _evaluation_data(trial, forward)
        scope = m1.content_hash(data["input_hashes"])
        receipts = {}
        diagnostics = {}
        for arm in ("incumbent", "candidate", "search"):
            receipts[arm] = m1._policy_receipts(
                journal, data=data, policy=PolicySpec(**trial[arm]),
                start=forward[0]["date"], end=forward[-1]["date"], receipt_prefix=arm, receipt_scope_sha256=scope,
            )
            diagnostics[arm] = {
                scenario: project_receipt(receipt, receipt_id=f"{arm}:{scenario}", data=data)
                for scenario, receipt in receipts[arm].items()
            }
        scores = {arm: research_utility(receipts["incumbent"], receipts[arm]) for arm in ("candidate", "search")}
        reason = None
        if not scores["candidate"]["comparable"]:
            reason = "incomplete_candidate_comparison"
        elif any(
            packet["coverage"]["warnings"].get("post_entry_discontinuities")
            for arm in ("incumbent", "candidate") for packet in diagnostics[arm].values()
        ):
            reason = "price_discontinuity_requires_review"
        elif any(
            packet["summary"]["closed_trades"] < trial["minimum_closed_trades"]
            for arm in ("incumbent", "candidate") for packet in diagnostics[arm].values()
        ):
            reason = "insufficient_closed_trades"
        outcome = (
            {"verdict": "inconclusive", "reason": reason, "signed_effects": {}}
            if reason else m1._hypothesis_outcome({"response": trial["proposal"]}, scores["candidate"])
        )
        comparison = {
            arm: {
                scenario: diagnostic_delta(packet, diagnostics["incumbent"][scenario])
                for scenario, packet in diagnostics[arm].items()
            }
            for arm in ("candidate", "search")
        }
        spy = data["bars"].loc[data["bars"]["ticker"] == "SPY", "close"].tolist()
        previous_close = len(trial["warmup"]) - 1
        feedback = {
            "trial_sha256": m1.content_hash(trial),
            "observation_sha256": data["input_hashes"]["forward_observations"],
            "window": [forward[0]["date"], forward[-1]["date"]],
            "candidate": trial["candidate"],
            "candidate_sha256": m1.policy_hash(PolicySpec(**trial["candidate"])),
            "prediction": trial["proposal"]["prediction"],
            "hypothesis_outcome": outcome,
            "scores": scores,
            "comparison": comparison,
            "market_context": {
                "spy_return_prior_equal_length_window": spy[previous_close] / spy[previous_close - len(forward)] - 1,
                "spy_return_forward_window": spy[-1] / spy[previous_close] - 1,
            },
            "receipts": {
                arm: {scenario: packet["receipt_sha256"] for scenario, packet in result.items()}
                for arm, result in diagnostics.items()
            },
        }
        feedback["evidence_id"] = f"shadow:{m1.content_hash(feedback)}"
        journal.append("shadow_feedback", {"feedback": feedback, "diagnostics": diagnostics})
    return shadow_report(output)


def shadow_report(output: Path) -> dict[str, Any]:
    journal, trial = _open(output)
    observations = [
        {key: value for key, value in event["payload"].items() if key != "bars"}
        for event in journal.read("shadow_observation")
    ]
    pending = trial["sessions"][len(observations):]
    results = journal.read("shadow_feedback")
    registered = "registered_at" in trial
    status = "settled" if results else "awaiting_observations" if pending else "ready_to_settle"
    return {
        "status": status if registered else "awaiting_proposal",
        "trial_sha256": m1.content_hash(trial),
        "prepared_at": trial["prepared_at"],
        "registered_at": trial.get("registered_at"),
        "source": trial["source"],
        "symbols": trial["symbols"],
        "warmup_sessions": len(trial["warmup"]),
        "warmup_through": trial["warmup"][-1]["date"],
        "window": trial["sessions"],
        "incumbent": trial["incumbent"],
        "candidate": trial.get("candidate"),
        "search": trial.get("search"),
        "preregistration": trial.get("proposal"),
        "researcher_context_sha256": trial["context"]["context_sha256"],
        "prior_feedback": trial["prior_feedback"],
        "observations": observations,
        "coverage_gaps": [event["payload"] for event in journal.read("shadow_gap")],
        "next_session": pending[0] if registered and pending else None,
        "feedback": results[0]["payload"]["feedback"] if results else None,
    }


def shadow_request(output: Path) -> dict[str, Any]:
    """Read the exact request bound to the prepared forward window."""
    _, trial = _open(output)
    return trial["context"]
