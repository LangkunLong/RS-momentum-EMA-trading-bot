"""Versioned, receipt-only evaluation for price/volume research episodes."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from math import fsum, isfinite
from sys import float_info
from typing import Any

from core.price_volume_agents import canonical_json_bytes, content_hash, policy_hash, policy_primitive
from core.price_volume_research import (
    BASE_COST_SCENARIO,
    INITIAL_EQUITY_USD,
    STRESS_COST_SCENARIO,
    PolicySpec,
    _scenario_dict,
    research_utility,
)

SCENARIOS = {
    scenario.scenario_id: _scenario_dict(scenario) for scenario in (BASE_COST_SCENARIO, STRESS_COST_SCENARIO)
}
DRAWDOWN_TOLERANCE = 1e-12


@dataclass(frozen=True)
class EvaluationProfile:
    """Controller-owned dispatch with an immutable, serializable configuration."""

    contract_id: str
    profile_id: str
    configuration_json: str
    evaluate: Callable[..., dict[str, Any]]

    def pin(self) -> dict[str, Any]:
        configuration = json.loads(self.configuration_json)
        profile = {"contract_id": self.contract_id, "profile_id": self.profile_id, "configuration": configuration}
        return {**profile, "profile_sha256": content_hash(profile)}


def _settings(value: dict[str, Any]) -> str:
    return canonical_json_bytes(value).decode()


def _number(value: object) -> bool:
    return type(value) in (int, float) and -float_info.max <= value <= float_info.max and isfinite(value)


def _receipt_view(
    binding: object, scenario: str, policy: PolicySpec, scope: dict[str, Any], scope_sha256: str,
) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
    if binding is None:
        return {"status": "missing"}, None, "missing_receipt"
    if not isinstance(binding, dict):
        return {"status": "invalid"}, None, "invalid_receipt_binding"
    view = {key: binding.get(key) for key in ("receipt_id", "source_event_id", "result_sha256")}
    view["status"] = "invalid"
    raw = binding.get("result")
    if (
        not isinstance(raw, dict)
        or not isinstance(view["receipt_id"], str) or not view["receipt_id"].endswith(f":{scenario}")
        or not isinstance(view["source_event_id"], str) or not view["source_event_id"].endswith(f":{scenario}")
    ):
        return view, None, "invalid_receipt_binding"
    try:
        if view["result_sha256"] != content_hash(raw):
            return view, None, "invalid_receipt_digest"
        if binding.get("policy_hash") != policy_hash(policy) or content_hash(raw.get("policy")) != policy_hash(policy):
            return view, None, "policy_mismatch"
        if content_hash(raw.get("scenario")) != content_hash(SCENARIOS[scenario]):
            return view, None, "scenario_mismatch"
    except (ValueError, TypeError):
        return view, None, "invalid_receipt_values"
    if (
        binding.get("scope_sha256") != scope_sha256
        or raw.get("input_hashes") != scope["data"]["input_hashes"]
        or (raw.get("start"), raw.get("end")) != (scope["panel"]["start"], scope["panel"]["end"])
    ):
        return view, None, "measurement_scope_mismatch"

    status, metrics = raw.get("status"), raw.get("metrics")
    if status == "incomplete":
        day, reason = raw.get("incomplete_date"), raw.get("incomplete_reason")
        if (
            "metrics" not in raw or metrics is not None or not isinstance(day, str)
            or not raw["start"] <= day <= raw["end"] or not isinstance(reason, str) or not reason
        ):
            return view, None, "invalid_incomplete_receipt"
        return {**view, "status": status, "incomplete_date": day, "incomplete_reason": reason}, None, "incomplete_receipt"
    if status != "complete" or not isinstance(metrics, dict) or any(
        raw.get(field) is not None for field in ("incomplete_date", "incomplete_reason")
    ):
        return view, None, "invalid_receipt_status"

    domains = {
        "cagr": lambda v: _number(v) and v > -1,
        "max_drawdown": lambda v: _number(v) and 0 <= v < 1,
        "closed_trade_count": lambda v: type(v) is int and v >= 0,
        "initial_equity": lambda v: _number(v) and v == scope["evaluator"]["initial_equity"],
        "total_return": lambda v: _number(v) and v > -1,
    }
    selected = {key: metrics.get(key) for key in domains}
    invalid = [key for key, check in domains.items() if selected[key] is not None and not check(selected[key])]
    if invalid:
        return {**view, "invalid_metrics": invalid}, None, "invalid_receipt_metrics"
    if raw["start"] == raw["end"] and selected["cagr"] is not None:
        return view, None, "cagr_on_zero_elapsed_days"
    missing = [key for key in domains if key != "total_return" and selected[key] is None]
    if missing:
        return {**view, "status": "missing", "metrics": selected, "missing_metrics": missing}, None, "missing_metrics"
    return {**view, "status": status, "metrics": selected, "active": selected["closed_trade_count"] > 0}, raw, None


def _diagnostics(raw: dict[str, Any]) -> dict[str, Any]:
    metrics = raw["metrics"]
    output = {key: metrics.get(key) for key in ("mean_exposure", "turnover", "friction_costs")}
    equity = raw.get("daily_equity")
    output.update(downside_deviation=None, expected_shortfall_95=None, eligible_sessions=None, tail_mass=None)
    if not isinstance(equity, list) or not equity or any(
        not isinstance(row, dict) or not _number(row.get("equity")) or row["equity"] <= 0 for row in equity
    ):
        return {**output, "path_reason": "missing_or_invalid_daily_equity"}
    values = [metrics["initial_equity"], *(row["equity"] for row in equity)]
    returns = [current / previous - 1 for previous, current in zip(values[:-1], values[1:], strict=True)]
    if not all(isfinite(value) for value in returns):
        return {**output, "path_reason": "nonfinite_daily_return"}
    mass = 0.05 * len(returns)
    losses = sorted((-value for value in returns), reverse=True)
    whole = int(mass)
    return {
        **output,
        "downside_deviation": (fsum(min(value, 0) ** 2 for value in returns) / len(returns)) ** 0.5,
        "expected_shortfall_95": fsum(
            [loss / mass for loss in losses[:whole]] + [((mass - whole) / mass) * losses[whole]]
        ),
        "eligible_sessions": len(returns), "tail_mass": mass, "low_tail_support": mass < 10,
        "fill_count": len(raw["fills"]) if isinstance(raw.get("fills"), list) else None,
        "end_open_count": len(raw["open_positions"]) if isinstance(raw.get("open_positions"), list) else None,
        "warnings": raw.get("coverage_warnings"),
    }


def score_m1(
    *, profile: dict[str, Any], scope: dict[str, Any], reference_policy: PolicySpec, candidate_policy: PolicySpec,
    reference_receipts: dict[str, Any], candidate_receipts: dict[str, Any],
) -> dict[str, Any]:
    """Compare receipt pairs against a trusted measurement scope and explicit comparator."""
    scope_hash = content_hash(scope)
    provenance = {
        **profile, "measurement_scope_sha256": scope_hash,
        "reference_policy_hash": policy_hash(reference_policy), "candidate_policy_hash": policy_hash(candidate_policy),
        "reference_policy": policy_primitive(reference_policy), "candidate_policy": policy_primitive(candidate_policy),
    }
    result = {
        "strategy_status": "noncomparable", "comparable": False, "reason_codes": [],
        "scenario_results": {}, "legacy_m1_utility": None, "signed_worst_cagr_gain": None,
        "max_drawdown_violation": None, "search_key": None, "measured_gain_pass": None,
        "guards": {"activity": None, "drawdown": None}, "promotion_status": "not_evaluated",
        "provenance": provenance,
    }
    reasons = result["reason_codes"]
    pairs = {"reference": reference_receipts, "candidate": candidate_receipts}
    if any(not isinstance(pair, dict) or set(pair) - SCENARIOS.keys() for pair in pairs.values()):
        reasons.append({"code": "unexpected_scenario_set"})
        return {**result, "strategy_status": "invalid"}

    validated = {role: {} for role in pairs}
    invalid = False
    for scenario, costs in SCENARIOS.items():
        row = result["scenario_results"][scenario] = {"scenario": costs, "comparable": False}
        for role, pair in pairs.items():
            policy = reference_policy if role == "reference" else candidate_policy
            view, raw, reason = _receipt_view(pair.get(scenario), scenario, policy, scope, scope_hash)
            row[role] = view
            if reason:
                reasons.append({"code": reason, "scenario": scenario, "role": role})
                invalid |= view["status"] == "invalid"
            if raw is not None:
                validated[role][scenario] = raw
                view["diagnostics"] = _diagnostics(raw)
        if scenario not in validated["candidate"] or scenario not in validated["reference"]:
            continue
        candidate, reference = (row[role]["metrics"] for role in ("candidate", "reference"))
        gain = candidate["cagr"] - reference["cagr"]
        delta = candidate["max_drawdown"] - reference["max_drawdown"]
        limit = reference["max_drawdown"] + DRAWDOWN_TOLERANCE
        active = candidate["closed_trade_count"] > 0
        drawdown = candidate["max_drawdown"] <= limit
        row.update(
            comparable=True, cagr_gain=gain, drawdown_delta=delta, drawdown_limit=limit,
            drawdown_violation=0.0 if drawdown else delta, activity_pass=active, drawdown_pass=drawdown,
        )
        for failed, code in (
            (not active, "inactive_candidate"), (not drawdown, "excess_drawdown"), (gain <= 0, "no_strict_gain"),
        ):
            if failed:
                reasons.append({"code": code, "scenario": scenario})

    rows = result["scenario_results"].values()
    if not all(row["comparable"] for row in rows):
        return {**result, "strategy_status": "invalid" if invalid else "noncomparable"}

    legacy = research_utility(validated["reference"], validated["candidate"])
    gain = min(row["cagr_gain"] for row in rows)
    violation = max(row["drawdown_violation"] for row in rows)
    activity, drawdown = legacy["activity_guard_passed"], legacy["drawdown_guard_passed"]
    if not activity:
        status, key = "inactive", [0, 0, 0]
    elif not drawdown:
        status, key = "active_infeasible", [1, -violation, gain]
    else:
        status, key = "active_feasible", [2, 0, gain]
    return {
        **result, "strategy_status": status, "comparable": True, "legacy_m1_utility": legacy["utility"],
        "signed_worst_cagr_gain": gain, "max_drawdown_violation": violation, "search_key": key,
        "measured_gain_pass": legacy["utility"] > 0, "guards": {"activity": activity, "drawdown": drawdown},
    }


def evaluate_researcher(
    *, profile: dict[str, Any], strategy_profile: dict[str, Any], slots: int,
    records: list[dict[str, Any]], status: str, scope_sha256: str,
) -> dict[str, Any]:
    """Summarize a distinct discovery trajectory, with null terminal scores for censored comparisons."""
    best = best_key = first = None
    best_policies: list[str] = []
    shadow_policies: list[str] = []
    seen: set[str] = set()
    counts = dict.fromkeys(("valid", "duplicate", "invalid", "incomplete"), 0)
    curve = []
    evaluator_gaps = 0
    for slot, record in enumerate(records, 1):
        counts[record["status"]] += 1
        score = record["p0_score"]
        policy = record["candidate_policy_hash"]
        if score is not None:
            provenance = score["provenance"]
            if (
                provenance["profile_sha256"] != strategy_profile["profile_sha256"]
                or provenance["measurement_scope_sha256"] != scope_sha256
            ):
                raise ValueError("cannot aggregate incompatible strategy profiles or measurement scopes")
            evaluator_gaps += not (score["comparable"] and record["parent_score"]["comparable"])
        if record["status"] == "valid" and policy not in seen:
            seen.add(policy)
            gain, key = score["legacy_m1_utility"], score["search_key"]
            if gain > 0 and (best is None or gain >= best):
                if best is None or gain > best:
                    first = slot if first is None else first
                    best, best_policies = gain, []
                best_policies.append(policy)
            if best_key is None or key >= best_key:
                if best_key is None or key > best_key:
                    best_key, shadow_policies = key, []
                shadow_policies.append(policy)
        curve.append({"slot": slot, "best_observed_m1_gain": best, "best_observed_shadow_key": best_key})
    comparable = status == "complete" and len(records) == slots and bool(seen) and not evaluator_gaps
    if comparable:
        curve = [{**point, "best_observed_m1_gain": point["best_observed_m1_gain"] or 0.0} for point in curve]
    return {
        "profile": profile, "strategy_profile": strategy_profile, "comparable": comparable,
        "best_eligible_m1_gain": (best or 0.0) if comparable else None,
        "best_observed_positive_m1_gain": best, "best_eligible_policy_hashes": best_policies,
        "experiments_to_first_improvement": first, "best_so_far": curve,
        "best_observed_shadow_key": best_key, "shadow_policy_hashes": shadow_policies,
        "proposal_counts": counts, "distinct_comparable_candidates": len(seen),
        "noncomparable_measurements": evaluator_gaps,
        "unsettled_slots": slots - len(records),
        "legacy_two_proposal_m1_mean": {
            "schedule": "original M1 fixed-P0 campaign panels, exactly two slots",
            "status": "separate_campaign",
            "entry_point": "price_volume_research.py report",
        },
    }


M1_PAIRED = EvaluationProfile(
    "strategy-score/m1-paired-v0.1", "m1-paired", _settings({
        "p0": policy_primitive(PolicySpec()), "scenarios": SCENARIOS, "initial_equity": INITIAL_EQUITY_USD,
        "drawdown_tolerance": DRAWDOWN_TOLERANCE, "minimum_closed_trades_per_scenario": 1,
    }), score_m1,
)
EPISODE_DISCOVERY = EvaluationProfile(
    "researcher-score/bounded-discovery-v1", "m1-discovery", _settings({
        "endpoint": "best_distinct_eligible_m1_gain", "fallback": "zero_only_in_completed_comparable_episode",
        "shadow": "best_distinct_ordinal_key", "legacy": "original_two_proposal_fixed_p0_schedule",
    }), evaluate_researcher,
)
