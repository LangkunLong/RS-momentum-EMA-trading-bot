"""Rebuild the feedback study readout and evidence-only review packets from journals."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import core.price_volume_agents as m1
from core.price_volume_feedback import COMPARISONS, STUDY_KIND
from core.price_volume_feedback_memory import MEMORY_ARMS, NEGATIVE_FINDINGS

RUBRIC = (
    "fact_and_citation_accurate",
    "isolated_change_follows_from_evidence",
    "prediction_can_be_contradicted",
    "measurement_distinguishes_alternative",
)
UTILITY_TARGET = 0.01


def _memory_report(
    journal: m1.CampaignJournal | None, intents: dict[str, Any], proposals: list[dict[str, Any]],
) -> dict[str, Any]:
    citations = {proposal["event_id"]: set(proposal.get("used_evidence_ids", ())) for proposal in proposals}
    selections = []
    for row in journal.read("memory_selected") if journal else ():
        selection = row["payload"]
        call_id = selection["event_id"]
        request = intents.get(call_id, {}).get("request", {})
        items = request.get("historical_feedback", {}).get("items", [])
        cited = citations.get(call_id, set())
        selections.append({
            **selection,
            "dispatched": call_id in intents,
            "omitted_by_budget": len(selection["retrieved"]) - len(selection["packed"]),
            "shown": [item["evidence_id"] for item in items],
            "cited": [item["evidence_id"] for item in items if item["evidence_id"] in cited],
            "prior_session_shown": [item["evidence_id"] for item in items if item["origin"] == "prior_session"],
            "negative_cited": [
                item["evidence_id"] for item in items
                if item["finding"] in NEGATIVE_FINDINGS and item["evidence_id"] in cited
            ],
        })
    return {
        "selections": selections,
        **{key: sum(len(row[key]) for row in selections) for key in ("shown", "cited", "prior_session_shown", "negative_cited")},
    }


def _arm_report(
    directory: Path, slots: int, reviews: dict[str, Any], packets: dict[str, Any],
    *, is_model: bool,
) -> dict[str, Any]:
    events = (directory / "events.sqlite3").exists()
    journal = m1.CampaignJournal(directory) if events else None
    proposals = [event["payload"] for event in journal.read("feedback_proposal")] if journal else []
    intents = {
        event["payload"]["call_id"]: event["payload"] for event in journal.read("dispatch_intent")
    } if journal else {}
    results = {
        event["payload"]["call_id"]: event["payload"]["result"]
        for kind in ("worker_settled", "worker_failed") for event in journal.read(kind)
    } if journal else {}
    metered = [results[call] for call in intents if call in results and results[call].get("usage") is not None]
    usage_known = len(metered) == len(intents)
    usage = m1._usage_totals(metered) if usage_known else None
    costs = [result.get("provider_cost_usd") for result in metered]
    provider_cost = str(sum(map(Decimal, costs), start=Decimal(0))) if usage_known and all(
        cost is not None for cost in costs
    ) else None
    reviewable, approved, reviewed = 0, 0, 0
    rubric_pass_counts = dict.fromkeys(RUBRIC, 0)
    utility, first_target_slot = 0.0, None
    positive_slots = []

    for proposal in proposals:
        comparison = proposal["p0_utility"]
        if comparison["comparable"]:
            utility += comparison["utility"]
            if first_target_slot is None and comparison["utility"] >= UTILITY_TARGET:
                first_target_slot = proposal["slot"]
        if not is_model or not proposal["utility"]["comparable"] or not comparison["comparable"]:
            continue
        call_id = proposal["event_id"]
        intent = intents[call_id]
        review_id = m1.content_hash({
            "pair_arm": directory.parts[-2:],
            "call_id": call_id,
            "request_sha256": intent["request_sha256"],
        })
        # The reviewer sees the facts the proposer saw and its pre-execution
        # claim. No outcome of this proposal or arm label is included.
        packets[review_id] = {
            "evidence": intent["request"],
            "proposal": results[call_id]["response"],
        }
        reviewable += 1
        if review_id in reviews:
            votes = reviews[review_id]
            if (not isinstance(votes, dict) or set(votes) != set(RUBRIC)
                    or any(type(value) is not bool for value in votes.values())):
                raise ValueError(f"review {review_id} must contain the four boolean rubric fields")
            reviewed += 1
            for check, passed in votes.items():
                rubric_pass_counts[check] += int(passed)
            if all(votes.values()):
                approved += 1
                positive_slots.append(proposal["slot"])

    tokens = (usage["input_tokens"] + usage["output_tokens"]) if usage else 0
    complete = len(proposals) == slots
    report = {
        "scheduled_slots": slots,
        "completed_slots": len(proposals),
        "dispatches": len(intents),
        "structured_responses": sum(result["status"] == "complete" for result in metered),
        "unknown_usage_dispatches": len(intents) - len(metered),
        "usage": usage,
        "provider_cost_usd": provider_cost if is_model and intents else None,
        "known_worker_seconds": sum(result.get("elapsed_seconds", 0.0) for result in results.values()),
        "failed_dispatches": [
            {"call_id": call, "status": results.get(call, {}).get("status", "unsettled")}
            for call in intents if call not in results or results[call]["status"] != "complete"
        ],
        "structurally_valid": sum(proposal.get("structurally_valid", proposal["valid"]) for proposal in proposals),
        "unique_evaluated": sum(proposal["valid"] for proposal in proposals),
        "duplicates": sum(proposal["duplicate"] for proposal in proposals),
        "comparable": sum(proposal["p0_utility"]["comparable"] for proposal in proposals),
        "candidate_scenario_evaluations": len(journal.read("policy_evaluated")) if journal else 0,
        "receipt_cache_hits": len(journal.read("policy_evaluation_reused")) if journal else 0,
        "p0_utility_sum": utility,
        "p0_utility_per_offered_slot": utility / slots,
        "p0_utility_per_1000_tokens": utility * 1000 / tokens if tokens else None,
        "first_slot_at_p0_utility_target": first_target_slot,
        "reviewable": reviewable,
        "reviewed": reviewed,
        "rubric_pass_counts": rubric_pass_counts if reviewed else None,
        "informative": approved if is_model and complete and reviewable == reviewed else None,
        "informative_yield": approved / slots if is_model and complete and reviewable == reviewed else None,
        "rubric_passed_slots": positive_slots,
        "proposals": [{key: value for key, value in proposal.items() if key != "summary"} for proposal in proposals],
    }
    if directory.name in MEMORY_ARMS:
        report["historical_feedback"] = _memory_report(journal, intents, proposals)
    return report


def feedback_report(output: Path, *, reviews: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Report progress or outcomes without access to market data or a model."""
    journal = m1.CampaignJournal(output)
    identity = journal.read("campaign_started")[0]["payload"]["identity"]
    if identity.get("kind") != STUDY_KIND:
        raise ValueError("the output is not a diagnostic feedback study")
    if reviews is not None and not isinstance(reviews, dict):
        raise ValueError("reviews must be keyed by the identifiers in the review packets")
    reviews = reviews if reviews is not None else {}
    packets: dict[str, Any] = {}
    model_arms = COMPARISONS[identity.get("comparison", "diagnostics")]
    control, treatment = model_arms
    delta = f"{treatment}_minus_{control}"
    slots = identity["slots_per_pair"]
    pairs = []
    for pair in range(1, identity["pairs"] + 1):
        arms = {
            arm: _arm_report(output / f"pair-{pair}" / arm, slots, reviews, packets, is_model=arm in model_arms)
            for arm in (*model_arms, "search")
        }
        baseline, challenger = (arms[arm] for arm in model_arms)
        first, second = baseline["informative_yield"], challenger["informative_yield"]
        pairs.append({
            "pair": pair,
            "arms": arms,
            f"{delta}_yield": second - first if first is not None and second is not None else None,
            f"{delta}_p0_utility_per_slot": (
                challenger["p0_utility_per_offered_slot"] - baseline["p0_utility_per_offered_slot"]
                if baseline["completed_slots"] == challenger["completed_slots"] == slots else None
            ),
        })
    if reviews.keys() - packets.keys():
        raise ValueError("reviews include identifiers outside this study's reviewable proposals")
    model_settings = journal.read("feedback_model_settings")
    modeled = [pair["arms"][arm] for pair in pairs for arm in model_arms]
    complete = all(arm["completed_slots"] == slots for arm in modeled)
    model_runtime = model_settings[0]["payload"]["runtime"] if model_settings else None
    differences = [pair[f"{delta}_yield"] for pair in pairs]
    mean_delta = sum(differences) / len(differences) if all(value is not None for value in differences) else None
    report = {
        "status": "complete" if complete else "incomplete" if model_settings else "control_only",
        "study": identity,
        "model_runtime": model_runtime,
        "genuine_model_outputs": bool(
            model_runtime and model_runtime["worker_kind"] != "scripted_worker"
            and any(arm["structured_responses"] for arm in modeled)
        ),
        "model_dispatches": sum(arm["dispatches"] for arm in modeled),
        "planned_model_dispatches": len(modeled) * slots,
        "shared_p0_scenario_evaluations": len(journal.read("policy_evaluated")),
        "p0_utility_target": UTILITY_TARGET,
        "episode_limitation": "All pairs repeat the same development episode. Treat paired differences as descriptive.",
        "mean_paired_informative_yield_difference": mean_delta,
        "pairs": pairs,
    }
    return report, {"rubric": list(RUBRIC), "packets": dict(sorted(packets.items()))}
