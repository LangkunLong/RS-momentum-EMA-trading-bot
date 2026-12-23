"""Bounded comparison of researcher instructions using the existing M1 controller."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from decimal import Decimal
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import monotonic
from typing import Any

import pandas as pd

import core.price_volume_agents as m1
from core.price_volume_diagnostics import project_receipt
from core.price_volume_model import _openrouter_schema, budget_reservation, invoke_openrouter
from core.price_volume_research import (
    PolicySpec,
    aggregate_research_score,
    load_existing_data,
    research_prefix_digest,
    retrospective_universe,
)

GEPA_VERSION = "0.1.4"
PANELS = ("development", "selection")
CALL_LIMITS = {"a0": 8, "m1": 9, "gepa": 9}
COMPONENTS = ("instruction", "research_notes")


def _components(agent: dict[str, Any]) -> dict[str, str]:
    return {key: agent[key] for key in COMPONENTS}


def comparison_plan(
    development: Path, selection: Path, *, seed: int, feedback: str, approval: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Verify input boundaries and describe exactly what an operator would authorize."""
    try:
        gepa_version = version("gepa")
    except PackageNotFoundError:
        raise m1.CampaignBlocked("install the optional GEPA dependency with pip install '.[gepa]'") from None
    if gepa_version != GEPA_VERSION:
        raise m1.CampaignBlocked(f"the comparison requires GEPA {GEPA_VERSION}")
    if type(seed) is not int or not 0 <= seed < 2**32 or feedback not in ("aggregate", "enriched"):
        raise ValueError("use a nonnegative 32-bit seed and aggregate or enriched feedback")
    data = {}
    for panel, root in zip(PANELS, (development, selection), strict=True):
        start, end = m1.PANEL_RANGES[panel]
        manifest = json.loads((root / "bundle_manifest.json").read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("data_cutoff") != end:
            raise m1.CampaignBlocked(f"{panel} requires a prepared prefix ending {end}")
        market = load_existing_data(root)
        m1._require_panel_input(market, panel_id=panel)
        if market["metadata"]["bundle_kind"] != "price_volume_chronological_prefix_v1":
            raise m1.CampaignBlocked(f"{panel} requires a prepared chronological prefix")
        if start not in market["sessions"] or market["sessions"].index(start) < 200:
            raise m1.CampaignBlocked(f"{panel} requires its first SPY session and 200 warmup sessions")
        data[panel] = market
    cutoff = m1.PANEL_RANGES["development"][1]
    if len({research_prefix_digest(market, cutoff) for market in data.values()}) != 1:
        raise m1.CampaignBlocked("the two bundles disagree on the development prefix")

    synthetic = [market["provenance"].get("alpaca_adjustment") == "synthetic" for market in data.values()]
    if (approval is None and not all(synthetic)) or (approval is not None and any(synthetic)):
        raise m1.CampaignBlocked("scripted runs require synthetic prefixes and paid runs require historical prefixes")
    reservation = None
    if approval is not None:
        if approval.get("provider") != "openrouter" or not approval.get("model_snapshot"):
            raise m1.CampaignBlocked("the comparison requires a dated OpenRouter model and exact provider route")
        total = sum(CALL_LIMITS.values())
        if approval.get("prior_dispatch_intents", 0) + total > m1.NORMAL_DISPATCH_BUDGET:
            raise m1.CampaignBlocked("the matched campaign does not fit the approved dispatch limit")
        reservation = budget_reservation(approval, total - 1)

    root = Path(__file__).resolve().parents[1]
    sources = ("core/price_volume_gepa.py", "core/price_volume_diagnostics.py", "scripts/gepa_research.py")
    if approval is None:
        sources += ("scripts/m1_offline_demo.py",)
    order = list(CALL_LIMITS)
    offset = seed % len(order)
    return {
        "study": "issue_172_gepa_v1",
        "seed": seed,
        "feedback": feedback,
        "synthetic": all(synthetic),
        "arm_order": order[offset:] + order[:offset],
        "max_dispatches": CALL_LIMITS,
        "panels": {panel: {
            "dates": m1.PANEL_RANGES[panel],
            "inputs": market["input_hashes"],
            "retrospective_universe": retrospective_universe(market),
        } for panel, market in data.items()},
        "a0_sha256": m1.agent_hash(m1.BASELINE_AGENT),
        "p0": m1.policy_primitive(PolicySpec()),
        "grammar": m1.STRATEGY_GRAMMAR,
        "approval": approval,
        "per_call_reservation": reservation,
        "reasoning_effort": "medium" if approval else m1.REASONING_EFFORT,
        "versions": {"gepa": gepa_version, "python": sys.version.split()[0], "pandas": pd.__version__,
                     "numpy": version("numpy"), "httpx": version("httpx")},
        "source_hashes": m1._campaign_source_hashes() | {name: m1.file_hash(root / name) for name in sources},
    }, data


def _diagnostics(journal, prefix, receipts, data):
    projections = {}
    for scenario, receipt in receipts.items():
        receipt_id = f"{prefix}:{scenario}"
        reused = journal.find("policy_evaluation_reused", "event_id", receipt_id)
        if reused:
            receipt_id = reused[0]["payload"]["source_event_id"]
        packet = project_receipt(receipt, receipt_id=receipt_id, data=data)
        projections[scenario] = packet
    m1._event_once(journal, "diagnostic_packet", prefix, {"scenarios": projections})
    return {
        scenario: {
            key: packet[key] for key in ("version", "receipt_id", "receipt_sha256", "coverage", "summary", "undefined")
        } | {"exit_counts": packet["details"]["exit_counts"]}
        for scenario, packet in projections.items()
    }


class ResearchEpisodes:
    def __init__(self, journal: m1.CampaignJournal, data: dict, *, feedback: str, runtime: dict, worker: Callable):
        self.journal = journal
        self.data = data
        self.feedback = feedback
        self.runtime = runtime
        self.worker = worker
        self.counts = dict.fromkeys(PANELS, 0)
        self.validation: dict[str, dict] = {}
        self.baselines: dict[str, tuple[dict, dict | None]] = {}

    def run(self, panel: str, agent: dict) -> dict:
        if panel not in self.counts or self.counts[panel] >= 2:
            raise m1.CampaignBlocked("the episode is outside the two-per-panel budget and data allowlist")
        self.counts[panel] += 1
        episode_id = f"{panel}:episode-{self.counts[panel]}"
        data = self.data[panel]
        start, end = m1.PANEL_RANGES[panel]
        parent = PolicySpec()
        baseline_id = f"p0:{panel}"
        if panel not in self.baselines:
            p0 = m1._policy_receipts(self.journal, data=data, policy=parent, start=start, end=end,
                                     receipt_prefix=baseline_id)
            if not m1._p0_is_complete({panel: p0}):
                raise m1.CampaignBlocked(f"{panel} P0 has incomplete receipts")
            diagnostics = _diagnostics(self.journal, baseline_id, p0, data) if self.feedback == "enriched" else None
            self.baselines[panel] = (p0, diagnostics)
        p0, diagnostics = self.baselines[panel]
        m1._event_once(self.journal, "episode_started", episode_id, {"panel": panel, "agent_hash": m1.agent_hash(agent)})
        proposals, summaries = [], []
        for slot in (1, 2):
            evidence = m1._receipt_evidence_ids(panel)
            previous = summaries[-1] if summaries else None
            if previous:
                evidence.append(previous["evidence_id"])
            fields = {
                "phase": "sequential_research",
                "panel_id": panel, "panel_start": start, "panel_end": end, "proposal_index": slot,
                "parent_policy_hash": m1.policy_hash(parent), "evidence_ids": evidence,
                "hypothesis_contract": m1.HYPOTHESIS_CONTRACT, "sequential_feedback": previous,
                "evaluation_packet": m1._panel_packet(
                    panel_id=panel, panel=(start, end), data=data, p0_receipts=p0, evidence_ids=evidence,
                ),
            }
            if diagnostics is not None:
                fields["baseline_diagnostics"] = diagnostics
            request = m1._context(fields)
            call_id = f"{episode_id}:proposal:{slot}"
            proposal = m1._research_call(
                self.journal, agent=agent, request=request, call_id=call_id, runtime=self.runtime,
                worker=self.worker, parent_policy=parent, data=data, p0_evaluation=p0,
            )
            # Worker settlement retains invalid raw output. Only validated prose goes into later prompts.
            if not proposal["valid"]:
                proposal["prediction"] = None
            proposal["evidence_id"] = call_id
            proposal["duplicate_of"] = next(
                (item["evidence_id"] for item in proposals if item["valid"] and item["policy"] == proposal["policy"]), None,
            )
            summary = m1._proposal_summary(proposal, slot)
            if self.feedback == "enriched" and proposal["valid"]:
                summary["diagnostics"] = _diagnostics(
                    self.journal, f"{call_id}:policy", proposal["evaluation"]["scenarios"], data,
                )
            self.journal.append("episode_proposal", {"episode_id": episode_id, "summary": summary})
            proposals.append(proposal)
            summaries.append(summary)
        score = aggregate_research_score([proposal["utility"] for proposal in proposals])
        settled = [event["payload"]["result"] for event in self.journal.read("worker_settled")]
        costs = [result["provider_cost_usd"] for result in settled if "provider_cost_usd" in result]
        record = m1._event_once(self.journal, "episode_completed", episode_id, {
            "panel": panel, "agent_hash": m1.agent_hash(agent), "research_score": score,
            "all_valid": all(proposal["valid"] for proposal in proposals), "all_comparable": score["comparable"],
            "proposal_summaries": summaries, "usage": m1._usage_totals(proposals),
            "dispatches_so_far": m1._dispatch_count(self.journal),
            "scenario_backtests_so_far": len(self.journal.read("policy_evaluated")),
            "tokens_so_far": m1._usage_totals(settled),
            "cost_usd_so_far": str(sum(map(Decimal, costs))) if costs else None,
            "worker_seconds_so_far": sum(result.get("elapsed_seconds", 0) for result in settled),
        })
        if panel == "selection":
            self.validation.setdefault(m1.agent_hash(agent), record)
        return record

    def revise(self, agent: dict, development: dict) -> dict:
        if development["panel"] != "development":
            raise m1.CampaignBlocked("researcher reflection requires development evidence")
        return m1._revision_call(
            self.journal, agent=agent, generation=1, active_record={"development": [development]},
            selection_verdict={"decision": "reference_A0", "development_score": development["research_score"]},
            runtime=self.runtime, worker=self.worker,
        )

    def decision(self, candidate: dict | None) -> dict:
        if candidate is None or candidate == m1.BASELINE_AGENT:
            return {"decision": "retain", "reason": "no_challenger_selected"}
        return m1.decide_acceptance(
            self.validation[m1.agent_hash(m1.BASELINE_AGENT)], self.validation[m1.agent_hash(candidate)],
        )


class GepaResearchAdapter:
    """GEPA sees candidate text, development traces and validation scores."""

    def __init__(self, episodes: ResearchEpisodes):
        self.episodes = episodes
        self.seed_candidate = _components(m1.BASELINE_AGENT)
        self.agents = {m1.content_hash(self.seed_candidate): m1.BASELINE_AGENT}
        self.reflected = False
        self.reflection_failure = None

    def evaluate(self, batch, candidate, capture_traces=False):
        from gepa import EvaluationBatch

        if any(panel not in PANELS or (capture_traces and panel != "development") for panel in batch):
            raise m1.CampaignBlocked("GEPA can capture traces only for the development episode")
        agent = self.agents.get(m1.content_hash(candidate))
        if agent is None:
            raise m1.CampaignBlocked("GEPA candidate must come from A0 or a validated researcher revision")
        records = [self.episodes.run(panel, agent) for panel in batch]
        # GEPA needs an ordered scalar. Keep invalid/incomplete receipts and their original M1 scores in the journal.
        scores = [r["research_score"]["research_score"] if r["all_valid"] and r["all_comparable"] else -1.0
                  for r in records]
        return EvaluationBatch([r["event_id"] for r in records], scores, records if capture_traces else None)

    def batch_evaluate(self, items):
        # GEPA's default batching asks for traces even during post-mutation validation.
        return [self.evaluate(batch, candidate, capture_traces=batch == ["development"]) for candidate, batch in items]

    def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
        return {key: eval_batch.trajectories for key in components_to_update}

    def propose_new_texts(self, candidate, reflective_dataset, components_to_update):
        if self.reflected:
            raise m1.CampaignBlocked("GEPA has used its one reflection attempt")
        self.reflected = True
        try:
            development, = reflective_dataset["instruction"]
            agent = self.agents[m1.content_hash(candidate)]
            revision = self.episodes.revise(agent, development)
            child = revision["candidate_agent"]
            if child is None:
                return {}
            texts = _components(child)
            self.agents[m1.content_hash(texts)] = child
            return texts
        except Exception as exc:
            # GEPA retries callback errors internally. Stop after this iteration and surface the original error.
            self.reflection_failure = exc
            return {}

    def optimize(self, seed):
        from gepa import optimize

        result = optimize(
            seed_candidate=self.seed_candidate, adapter=self, trainset=["development"], valset=["selection"],
            module_selector="all", reflection_minibatch_size=1, max_metric_calls=4, seed=seed,
            stop_callbacks=lambda _: self.reflected, skip_perfect_score=False, cache_evaluation=False,
            logger=self,
        )
        if self.reflection_failure is not None:
            raise self.reflection_failure
        if not self.reflected:
            raise m1.CampaignBlocked("GEPA finished without invoking the registered reflection callback")
        best = self.agents[m1.content_hash(result.best_candidate)]
        return best, {
            "metric_calls": result.total_metric_calls, "candidates": result.candidates, "parents": result.parents,
            "validation_fitness": result.val_aggregate_scores, "best_index": result.best_idx,
        }

    def log(self, message):
        self.episodes.journal.append("gepa_log", {"message": message})


def _bounded_openrouter(agent, request, *, runtime, worker_dir):
    # The pinned provider's context length also bounds input tokens. Check the rendered envelope before POST.
    envelope = {"agent": agent, "request": request, "schema": _openrouter_schema(request)}
    if len(m1.canonical_json_bytes(envelope)) + 1024 > runtime["approval"]["input_tokens_per_call"]:
        raise m1.CampaignBlocked("rendered request and schema exceed the input reservation")
    return invoke_openrouter(agent, request, runtime=runtime, worker_dir=worker_dir)


def _arm_report(journal, elapsed, *, synthetic):
    intents = journal.read("dispatch_intent")
    results = [event["payload"]["result"] for event in journal.read("worker_settled")]
    metered = []
    for result in results:
        try:
            m1._require_metered_result(result, "report")
        except m1.CampaignBlocked:
            continue
        metered.append(result)
    costs = [r["provider_cost_usd"] for r in results if r.get("provider_cost_usd") is not None]
    proposals = [event["payload"]["summary"] for event in journal.read("episode_proposal")]
    return {
        "proposal_dispatches": sum(event["payload"]["request"]["phase"] != "self_revision" for event in intents),
        "reflection_dispatches": sum(event["payload"]["request"]["phase"] == "self_revision" for event in intents),
        "unknown_usage_dispatches": len(intents) - len(metered),
        "unknown_cost_dispatches": 0 if synthetic else len(intents) - len(costs),
        "metered_tokens": m1._usage_totals(metered),
        "metered_cost_usd": str(sum(map(Decimal, costs))) if costs else None,
        "scenario_backtests": len(journal.read("policy_evaluated")),
        "reused_scenarios": len(journal.read("policy_evaluation_reused")),
        "valid_proposals": sum(item["valid"] for item in proposals),
        "comparable_proposals": sum(item["valid"] and item["utility"]["comparable"] for item in proposals),
        "within_episode_duplicates": sum(item["duplicate_of"] is not None for item in proposals),
        "episodes": [event["payload"] for event in journal.read("episode_completed")],
        "wall_seconds": round(elapsed, 3),
    }


def run_comparison(
    output: Path, development: Path, selection: Path, *, seed: int = 172, feedback: str = "enriched",
    approval: dict[str, Any] | None = None, approved_plan_sha256: str | None = None,
    worker: Callable | None = None,
) -> dict[str, Any]:
    plan, data = comparison_plan(development, selection, seed=seed, feedback=feedback, approval=approval)
    digest = m1.content_hash(plan)
    if approval is not None:
        if digest != approved_plan_sha256 or worker is not None:
            raise m1.CampaignBlocked("paid inference requires the approved plan digest and the pinned OpenRouter worker")
        worker = invoke_openrouter
    elif worker is None:
        raise ValueError("a synthetic run requires a scripted worker")

    output = output.resolve()
    for protected in (development.resolve(), selection.resolve()):
        if output.is_relative_to(protected) or protected.is_relative_to(output):
            raise m1.CampaignBlocked("use new output separate from the episode bundles")
    runtime = m1._campaign_runtime(Path(__file__).resolve().parents[1], worker, {"approval": approval})
    if approval is not None:
        worker = _bounded_openrouter

    output.mkdir(parents=True)
    report = {"plan": plan, "plan_sha256": digest, "arms": {}, "status": "incomplete"}
    with m1.campaign_lock(output):
        reserved_before = (approval or {}).get("prior_dispatch_intents", 0)
        try:
            for arm in plan["arm_order"]:
                arm_runtime = runtime
                if approval is not None:
                    arm_runtime = {**runtime, "approval": {**approval, "prior_dispatch_intents": reserved_before}}
                journal = m1.CampaignJournal(output / arm, create_identity={
                    "plan": plan, "plan_sha256": digest, "arm": arm, "runtime": m1._runtime_identity(arm_runtime),
                })
                episodes = ResearchEpisodes(journal, data, feedback=feedback, runtime=arm_runtime, worker=worker)
                started = monotonic()
                decision = {}
                try:
                    if arm == "gepa":
                        child, gepa = GepaResearchAdapter(episodes).optimize(seed)
                        decision = {"gepa": gepa, "selection": episodes.decision(child)}
                    else:
                        development_result = episodes.run("development", m1.BASELINE_AGENT)
                        episodes.run("selection", m1.BASELINE_AGENT)
                        child = m1.BASELINE_AGENT
                        if arm == "m1":
                            child = episodes.revise(m1.BASELINE_AGENT, development_result)["candidate_agent"]
                        if child is not None:
                            episodes.run("development", child)
                            episodes.run("selection", child)
                        decision = {"selection": episodes.decision(child)}
                    journal.append("comparison_arm_completed", decision)
                finally:
                    report["arms"][arm] = _arm_report(journal, monotonic() - started, synthetic=plan["synthetic"]) | decision
                reserved_before += CALL_LIMITS[arm]
            report["status"] = "complete"
        except (m1.CampaignError, ValueError, OSError) as exc:
            report["blocker"] = str(exc)
            raise
        finally:
            (output / "report.json").write_bytes(m1.canonical_json_bytes(report))
    return report
