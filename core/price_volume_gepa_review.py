"""Independent evaluation and blinded hypothesis review for the GEPA comparison."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import core.price_volume_agents as m1
from core.price_volume_feedback_report import RUBRIC
from core.price_volume_gepa import (
    ARMS,
    SELECTION,
    Episode,
    _episode_identity,
    _load_episode,
    _reservation,
    _run_arms,
    _selection_record,
    _separate_output,
    _source_hashes,
    _verify_bundle_kind,
    _versions,
    _worker_runtime,
)


def _report(output: Path) -> dict:
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    if report["plan_sha256"] != m1.content_hash(report["plan"]):
        raise m1.CampaignBlocked("the report plan digest does not match")
    return report


def holdout_plan(search: Path, inputs: list[tuple[Episode, Path]], *, approval: dict | None):
    """Read frozen researchers without exposing these evaluation inputs to the optimizer."""
    report = _report(search)
    plan = report["plan"]
    if report["status"] != "complete" or plan["study"] != "issue_172_gepa_v2":
        raise m1.CampaignBlocked("independent evaluation requires a completed search")
    if (approval is None) != plan["synthetic"]:
        raise m1.CampaignBlocked("independent evaluation must match the search's synthetic or paid mode")
    sources, versions = _source_hashes(plan["synthetic"]), _versions()
    if plan["source_hashes"] != sources or plan["versions"] != versions:
        raise m1.CampaignBlocked("independent evaluation must use the frozen source and runtime")
    if approval is not None:
        keys = ("model", "model_snapshot", "endpoint", "input_tokens_per_call", "output_tokens_per_call")
        if any(approval.get(key) != plan["approval"].get(key) for key in keys):
            raise m1.CampaignBlocked("independent evaluation must use the same pinned model route and token envelope")
    if not inputs:
        raise ValueError("supply at least one independent episode")
    data, champions = {}, {}
    prior_end = date.fromisoformat(SELECTION[-1].end)
    for episode, root in inputs:
        start, end = date.fromisoformat(episode.start), date.fromisoformat(episode.end)
        if start <= prior_end or end < start or episode.name in data:
            raise m1.CampaignBlocked("independent episodes must be distinct, chronological, and after the search cutoff")
        data[episode.name] = _load_episode(root, episode)
        prior_end = end
    _verify_bundle_kind(data, approval)
    for arm in ARMS:
        journal = m1.CampaignJournal(search / arm)
        started = journal.read("campaign_started")[0]["payload"]["identity"]
        completed = journal.read("comparison_arm_completed")
        if (
            started["plan_sha256"] != report["plan_sha256"] or len(completed) != 1
            or completed[0]["payload"]["frozen_agent_sha256"] != report["arms"][arm]["frozen_agent_sha256"]
        ):
            raise m1.CampaignBlocked(f"{arm} does not have the reported frozen researcher")
        agent = completed[0]["payload"]["frozen_agent"]
        if m1.agent_hash(agent) != completed[0]["payload"]["frozen_agent_sha256"]:
            raise m1.CampaignBlocked(f"{arm} frozen researcher digest does not match")
        champions[arm] = agent

    return {
        "study": "issue_172_independent_evaluation_v1",
        "search_plan_sha256": report["plan_sha256"], "feedback": plan["feedback"],
        "arm_order": plan["arm_order"], "synthetic": plan["synthetic"], "approval": approval,
        "max_dispatches": dict.fromkeys(ARMS, 2 * len(inputs)),
        "per_call_reservation": _reservation(approval, 2 * len(inputs) * len(ARMS)),
        "reasoning_effort": plan["reasoning_effort"], "source_hashes": sources, "versions": versions,
        "panels": [_episode_identity(episode, data[episode.name]) for episode, _ in inputs],
        "frozen_agents_sha256": {arm: m1.agent_hash(agent) for arm, agent in champions.items()},
    }, data, champions


def run_holdout(output, search, inputs, *, worker=None, approval=None, approved_plan_sha256=None):
    plan, data, champions = holdout_plan(search, inputs, approval=approval)
    output = output.resolve()
    _separate_output(output, search.resolve(), *(root.resolve() for _, root in inputs))
    worker, runtime = _worker_runtime(plan, approved_plan_sha256, worker)
    tasks = tuple(episode for episode, _ in inputs)

    def evaluate(arm, episodes):
        agent = champions[arm]
        results = episodes.evaluate(agent, tasks)
        return {"frozen_agent_sha256": m1.agent_hash(agent), "independent_evaluation": _selection_record(results)}

    return _run_arms(output, plan, data, tasks, 1, worker, runtime, evaluate)


def hypothesis_review(output: Path, reviews: dict | None = None):
    """Export pre-experiment evidence and grade usefulness once independent votes are available."""
    report = _report(output)
    packets, results = {}, {}
    if reviews is not None and not isinstance(reviews, dict):
        raise ValueError("reviews must map review IDs to the four Boolean rubric judgments")
    for arm in report["arms"]:
        journal = m1.CampaignJournal(output / arm)
        intents = {event["payload"]["call_id"]: event["payload"]["request"]
                   for event in journal.read("dispatch_intent")}
        replies = {event["payload"]["call_id"]: event["payload"]["result"]
                   for event in journal.read("worker_settled")}
        for event in journal.read("episode_proposal"):
            proposal = event["payload"]["summary"]
            if not proposal["valid"] or not proposal["utility"]["comparable"]:
                continue
            call_id = proposal["evidence_id"]
            review_id = m1.content_hash([report["plan_sha256"], arm, call_id])
            packets[review_id] = {"evidence": intents[call_id], "proposal": replies[call_id]["response"]}
            results[review_id] = (arm, proposal["hypothesis_outcome"]["verdict"])

    if reviews is None:
        return {"rubric": list(RUBRIC), "packets": dict(sorted(packets.items()))}
    if reviews.keys() - packets.keys():
        raise ValueError("reviews contain unknown IDs")
    summary = {arm: {"reviewable": 0, "reviewed": 0, "informative": 0, "useful_refutations": 0}
               for arm in report["arms"]}
    for review_id, (arm, verdict) in results.items():
        counts = summary[arm]
        counts["reviewable"] += 1
        if review_id not in reviews:
            continue
        votes = reviews[review_id]
        if not isinstance(votes, dict) or set(votes) != set(RUBRIC) or any(type(v) is not bool for v in votes.values()):
            raise ValueError(f"review {review_id} must contain the four Boolean rubric judgments")
        informative = all(votes.values())
        counts["reviewed"] += 1
        counts["informative"] += informative
        counts["useful_refutations"] += informative and verdict == "rejected"
    for arm, counts in summary.items():
        offered = report["arms"][arm]["proposal_dispatches"]
        counts["offered"] = offered
        counts["informative_per_offer"] = (
            counts["informative"] / offered
            if counts["reviewed"] == counts["reviewable"] and offered else None
        )
    return {"plan_sha256": report["plan_sha256"], "arms": summary}
