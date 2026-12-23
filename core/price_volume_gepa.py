"""Bounded comparison of researcher instructions using the existing M1 controller."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from decimal import Decimal
from functools import partial
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import monotonic, sleep
from typing import Any

import pandas as pd

import core.price_volume_agents as m1
from core.price_volume_diagnostics import project_receipt
from core.price_volume_feedback import EVIDENCE_GUIDANCE
from core.price_volume_model import _openrouter_schema, budget_reservation, invoke_openrouter
from core.price_volume_research import (
    PolicySpec,
    aggregate_research_score,
    load_existing_data,
    prepare_research_prefix,
    research_prefix_digest,
    retrospective_universe,
)

GEPA_VERSION = "0.1.4"
ARMS = ("a0", "m1", "gepa")
COMPONENTS = ("instruction", "research_notes")
SOURCE_ROOT = Path(__file__).resolve().parents[1]
REFLECTIVE_TASK = (
    "Study the development experiments and their measured effects, including useful refutations, "
    "null results, sparse samples, and cost sensitivity. Infer a reusable way to generate more informative "
    "hypotheses on new episodes. Rewrite the instruction and research notes as a coherent researcher prompt. "
    "Consider retaining successful reasoning and trying a materially different approach to weak reasoning. "
    "Keep only transferable guidance and avoid encoding particular dates, policies, or measured outcomes as rules. "
    "Cite the supplied receipts and explain the mechanism and expected effect. "
    "Keep the evaluator, allowed changes, evidence contract, and scoring fixed."
)


@dataclass(frozen=True)
class Episode:
    name: str
    start: str
    end: str


TRAIN = (
    Episode("development-h1", "2021-01-04", "2021-06-30"),
    Episode("development-h2", "2021-07-01", "2021-12-31"),
)
SELECTION = (
    Episode("selection-h1", "2022-01-03", "2022-06-30"),
    Episode("selection-h2", "2022-07-01", "2022-12-30"),
)
SEARCH_EPISODES = TRAIN + SELECTION


@dataclass(frozen=True)
class SearchBudget:
    generations: int = 2
    mutations: int = 2

    def __post_init__(self):
        if any(type(value) is not int or value < 1 for value in (self.generations, self.mutations)):
            raise ValueError("generations and mutations must be positive integers")

    @property
    def challengers(self) -> int:
        return self.generations * self.mutations

    def dispatch_limits(self) -> dict[str, int]:
        proposals = (1 + self.challengers) * len(SEARCH_EPISODES) * 2
        return {"a0": proposals, "m1": proposals + self.challengers, "gepa": proposals + self.challengers}


def _components(agent: dict[str, Any]) -> dict[str, str]:
    return {key: agent[key] for key in COMPONENTS}


def prepare_comparison(source: Path, output: Path, *, retrospective_smoke: bool = False) -> None:
    source, output = source.resolve(), output.resolve()
    _separate_output(output, source)
    output.mkdir(parents=True)
    for episode in SEARCH_EPISODES:
        prepare_research_prefix(source, output / episode.name, end=episode.end, retrospective_smoke=retrospective_smoke)


def _load_episode(root: Path, episode: Episode) -> dict[str, Any]:
    manifest = json.loads((root / "bundle_manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("data_cutoff") != episode.end:
        raise m1.CampaignBlocked(f"{episode.name} requires a prepared prefix ending {episode.end}")
    market = load_existing_data(root)
    m1._require_panel_input(market, panel_id=episode.name, cutoff=episode.end)
    if market["metadata"].get("bundle_kind") != "price_volume_chronological_prefix_v1":
        raise m1.CampaignBlocked(f"{episode.name} requires a prepared chronological prefix")
    if episode.start not in market["sessions"] or market["sessions"].index(episode.start) < 200:
        raise m1.CampaignBlocked(f"{episode.name} requires its first SPY session and 200 warmup sessions")
    return market


def _episode_identity(episode: Episode, market: dict) -> dict:
    return asdict(episode) | {
        "inputs": market["input_hashes"], "retrospective_universe": retrospective_universe(market),
    }


def _reservation(approval, total):
    if approval is None:
        return None
    if approval.get("provider") != "openrouter" or not approval.get("model_snapshot"):
        raise m1.CampaignBlocked("the comparison requires a dated OpenRouter model and exact provider route")
    return budget_reservation(approval, total - 1)


def _verify_bundle_kind(data, approval):
    synthetic = [market["provenance"].get("alpaca_adjustment") == "synthetic" for market in data.values()]
    if (approval is None and not all(synthetic)) or (approval is not None and any(synthetic)):
        raise m1.CampaignBlocked("scripted runs require synthetic prefixes and paid runs require historical prefixes")


def _versions() -> dict[str, str]:
    try:
        gepa_version = version("gepa")
    except PackageNotFoundError:
        raise m1.CampaignBlocked("install the optional GEPA dependency with pip install '.[gepa]'") from None
    if gepa_version != GEPA_VERSION:
        raise m1.CampaignBlocked(f"the comparison requires GEPA {GEPA_VERSION}")
    return {"gepa": gepa_version, "python": sys.version.split()[0], "pandas": pd.__version__,
            "numpy": version("numpy"), "httpx": version("httpx")}


def _source_hashes(synthetic: bool) -> dict[str, str]:
    sources = (
        "core/price_volume_gepa.py", "core/price_volume_gepa_review.py", "core/price_volume_diagnostics.py",
        "core/price_volume_feedback.py", "core/price_volume_feedback_report.py", "scripts/gepa_research.py",
    )
    if synthetic:
        sources += ("scripts/m1_offline_demo.py",)
    return m1._campaign_source_hashes() | {name: m1.file_hash(SOURCE_ROOT / name) for name in sources}


def comparison_plan(
    data_root: Path, *, seed: int, feedback: str, approval: dict[str, Any] | None,
    budget: SearchBudget = SearchBudget(), reflection: str = "reflective",
    dispatch_interval_seconds: int = 0,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Verify input boundaries and describe exactly what an operator would authorize."""
    versions = _versions()
    if type(seed) is not int or not 0 <= seed < 2**32 or feedback not in ("aggregate", "enriched"):
        raise ValueError("use a nonnegative 32-bit seed and aggregate or enriched feedback")
    if reflection not in ("reflective", "m1"):
        raise ValueError("reflection must be reflective or m1")
    if type(dispatch_interval_seconds) is not int or dispatch_interval_seconds < 0:
        raise ValueError("dispatch interval must be a nonnegative number of whole seconds")
    dispatch_limits = budget.dispatch_limits()
    reservation = _reservation(approval, sum(dispatch_limits.values()))
    data = {episode.name: _load_episode(data_root / episode.name, episode) for episode in SEARCH_EPISODES}
    for previous, current in zip(SEARCH_EPISODES, SEARCH_EPISODES[1:], strict=False):
        if research_prefix_digest(data[previous.name], previous.end) != research_prefix_digest(
            data[current.name], previous.end,
        ):
            raise m1.CampaignBlocked(f"{current.name} disagrees with the {previous.name} prefix")
    _verify_bundle_kind(data, approval)
    offset = seed % len(ARMS)
    return {
        "study": "issue_172_gepa_v2",
        "seed": seed,
        "feedback": feedback,
        "synthetic": approval is None,
        "arm_order": list(ARMS[offset:] + ARMS[:offset]),
        "search": asdict(budget) | {"gepa_reflection": reflection, "candidate_selection": "pareto",
                                    "sampling": "independent", "acceptance": "strict_improvement"},
        "max_dispatches": dispatch_limits,
        "dispatch_interval_seconds": dispatch_interval_seconds,
        "max_scenario_backtests_per_arm": (2 + 4 * (1 + budget.challengers)) * len(SEARCH_EPISODES),
        "panels": [_episode_identity(episode, data[episode.name]) for episode in SEARCH_EPISODES],
        "a0_sha256": m1.agent_hash(m1.BASELINE_AGENT),
        "p0": m1.policy_primitive(PolicySpec()),
        "grammar": m1.STRATEGY_GRAMMAR,
        "approval": approval,
        "per_call_reservation": reservation,
        "reasoning_effort": "medium" if approval else m1.REASONING_EFFORT,
        "versions": versions,
        "source_hashes": _source_hashes(approval is None),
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
    def __init__(
        self, journal: m1.CampaignJournal, data: dict, *, tasks: tuple[Episode, ...],
        feedback: str, runtime: dict, worker: Callable, episodes_per_task: int, dispatch_limit: int,
        before_dispatch: Callable[[], None] | None = None,
    ):
        self.journal = journal
        self.data = data
        self.tasks = {episode.name: episode for episode in tasks}
        self.feedback = feedback
        self.runtime = runtime
        self.worker = worker
        self.counts = dict.fromkeys(self.tasks, 0)
        self.episodes_per_task = episodes_per_task
        self.dispatch = partial(m1._dispatch_once, comparison_limit=dispatch_limit, before_dispatch=before_dispatch)
        self.baselines: dict[str, tuple[dict, dict | None]] = {}
        self.observations: dict[tuple[str, str], dict] = {}
        self.seen_policies: dict[tuple[str, str], str] = {}
        self.started = monotonic()

    def run(self, panel: str, agent: dict, *, repeat: bool = False) -> dict:
        if panel not in self.tasks:
            raise m1.CampaignBlocked("the episode is outside the data allowlist")
        agent_hash = m1.agent_hash(agent)
        key = (panel, agent_hash)
        if not repeat and key in self.observations:
            record = self.observations[key]
            self.journal.append("episode_reused", {"episode_id": record["event_id"], "agent_hash": agent_hash})
            return record
        if self.counts[panel] >= self.episodes_per_task:
            raise m1.CampaignBlocked("the episode is outside the reserved per-task budget")
        self.counts[panel] += 1
        episode_id = f"{panel}:episode-{self.counts[panel]}"
        data = self.data[panel]
        episode = self.tasks[panel]
        start, end = episode.start, episode.end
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
            fields["evidence_guidance"] = EVIDENCE_GUIDANCE + " Aim for a rationale of at most 600 characters."
            request = m1._context(fields)
            call_id = f"{episode_id}:proposal:{slot}"
            proposal = m1._research_call(
                self.journal, agent=agent, request=request, call_id=call_id, runtime=self.runtime,
                worker=self.worker, parent_policy=parent, data=data, p0_evaluation=p0, dispatch=self.dispatch,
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
            if proposal["valid"]:
                policy_key = panel, m1.content_hash(proposal["policy"])
                summary["prior_policy_attempt"] = self.seen_policies.setdefault(policy_key, call_id)
                if summary["prior_policy_attempt"] == call_id:
                    summary["prior_policy_attempt"] = None
            self.journal.append("episode_proposal", {"episode_id": episode_id, "summary": summary})
            proposals.append(proposal)
            summaries.append(summary)
        score = aggregate_research_score([proposal["utility"] for proposal in proposals])
        record = m1._event_once(self.journal, "episode_completed", episode_id, {
            "panel": panel, "agent_hash": m1.agent_hash(agent), "research_score": score,
            "all_valid": all(proposal["valid"] for proposal in proposals), "all_comparable": score["comparable"],
            "proposal_summaries": summaries, "usage": m1._usage_totals(proposals),
            **self.progress(),
        })
        self.observations.setdefault(key, record)
        return record

    def progress(self) -> dict:
        settled = [event["payload"]["result"] for event in self.journal.read("worker_settled")]
        costs = [result["provider_cost_usd"] for result in settled if "provider_cost_usd" in result]
        return {
            "dispatches_so_far": m1._dispatch_count(self.journal),
            "scenario_backtests_so_far": len(self.journal.read("policy_evaluated")),
            "reused_scenarios_so_far": len(self.journal.read("policy_evaluation_reused")),
            "tokens_so_far": m1._usage_totals(settled),
            "cost_usd_so_far": str(sum(map(Decimal, costs))) if costs else None,
            "worker_seconds_so_far": sum(result.get("elapsed_seconds", 0) for result in settled),
            "wall_seconds_so_far": round(monotonic() - self.started, 3),
        }

    def evaluate(self, agent: dict, tasks: tuple[Episode, ...], *, repeat: bool = False) -> list[dict]:
        return [self.run(task.name, agent, repeat=repeat) for task in tasks]

    def revise(self, agent: dict, development: list[dict], *, attempt: int, reflective: bool = False) -> dict:
        if {record["panel"] for record in development} != {task.name for task in TRAIN}:
            raise m1.CampaignBlocked("researcher reflection requires the registered development evidence")
        compact = []
        for record in sorted(development, key=lambda item: item["panel"]):
            summaries = []
            for proposal in record["proposal_summaries"]:
                summary = {key: proposal[key] for key in (
                    "evidence_id", "valid", "reason", "policy", "prediction", "hypothesis_outcome", "utility",
                )}
                if isinstance(summary["prediction"], dict):
                    prediction = summary["prediction"]
                    rationale = prediction["rationale"].encode("utf-8")[:300].decode("utf-8", errors="ignore")
                    summary["prediction"] = {**prediction, "rationale": rationale,
                                             "rationale_truncated": rationale != prediction["rationale"]}
                if "diagnostics" in proposal:
                    summary["diagnostics"] = {
                        scenario: {
                            "receipt_id": packet["receipt_id"], "receipt_sha256": packet["receipt_sha256"],
                            "coverage": {key: packet["coverage"][key] for key in ("complete", "observed_sessions")},
                            "summary": {key: packet["summary"][key] for key in (
                                "closed_trades", "sharpe", "sortino", "profit_factor", "expectancy_usd",
                            )},
                            "exit_counts": packet["exit_counts"],
                        }
                        for scenario, packet in proposal["diagnostics"].items()
                    }
                summaries.append(summary)
            compact.append({"proposal_summaries": summaries})
        return m1._revision_call(
            self.journal, agent=agent, generation=attempt, active_record={"development": compact},
            selection_verdict={"decision": "development_evidence", "scores": {
                record["panel"]: record["research_score"] for record in development
            }},
            runtime=self.runtime, worker=self.worker, dispatch=self.dispatch,
            revision_task=REFLECTIVE_TASK if reflective else None,
        )


def _selection_record(records: list[dict]) -> dict:
    comparable = all(record["all_comparable"] for record in records)
    return {
        "all_valid": all(record["all_valid"] for record in records),
        "all_comparable": comparable,
        "research_score": {"research_score": (
            sum(record["research_score"]["research_score"] for record in records) / len(records)
            if comparable else None
        )},
        "usage": m1._usage_totals(records),
    }


def _track_revision(journal, revision, agents, *, attempt, generation, record_event=None):
    child = revision["candidate_agent"]
    text_hash = m1.content_hash(_components(child)) if child is not None else None
    repeated = agents.get(text_hash)
    write = journal.append if record_event is None else record_event
    write("researcher_mutation", {
        "attempt": attempt, "generation": generation, "call_id": revision["call_id"],
        "parent_agent_hash": revision["parent_agent_hash"], "candidate_agent_hash": revision["candidate_agent_hash"],
        "candidate_text_hash": text_hash, "reason": revision["reason"],
        "duplicate_of": m1.agent_hash(repeated) if repeated is not None else None,
    })
    if child is None or repeated is not None:
        return None
    agents[text_hash] = child
    return child


def _m1_search(episodes, budget, *, train=TRAIN, selection_tasks=SELECTION, record_event=None):
    write = episodes.journal.append if record_event is None else record_event
    parent = m1.BASELINE_AGENT
    agents = {m1.content_hash(_components(parent)): parent}
    development = episodes.evaluate(parent, train)
    incumbent = _selection_record(episodes.evaluate(parent, selection_tasks))
    baseline = incumbent
    history = []
    for attempt in range(1, budget.challengers + 1):
        revision = episodes.revise(parent, development, attempt=attempt)
        child = _track_revision(
            episodes.journal, revision, agents, attempt=attempt, generation=attempt, record_event=record_event,
        )
        decision = {"decision": "retain", "reason": "invalid_or_repeat_revision"}
        if child is not None:
            child_development = episodes.evaluate(child, train)
            selection = _selection_record(episodes.evaluate(child, selection_tasks))
            decision = m1.decide_acceptance(incumbent, selection)
            if decision["decision"] == "accepted":
                parent, development, incumbent = child, child_development, selection
        history.append(decision | {"attempt": attempt, "active_agent_sha256": m1.agent_hash(parent),
                                   "active_selection_score": incumbent["research_score"]["research_score"]}
                       | episodes.progress())
        write("m1_selection", history[-1])
    freeze = {"decision": "retain", "reason": "no_challenger_selected"}
    if parent != m1.BASELINE_AGENT:
        freeze = m1.decide_acceptance(baseline, incumbent)
        if freeze["decision"] != "accepted":
            parent = m1.BASELINE_AGENT
    return parent, {"generations": history, "selection": freeze}


class GepaResearchAdapter:
    """Pass immutable development feedback and score-only selection results to GEPA."""

    propose_new_texts = None

    def __init__(
        self, episodes: ResearchEpisodes, budget: SearchBudget = SearchBudget(), reflection: str = "reflective",
        *, train=TRAIN, selection=SELECTION, record_event=None,
    ):
        self.episodes = episodes
        self.budget = budget
        self.reflection = reflection
        self.train = train
        self.selection = selection
        self.record_event = record_event
        self.seed_candidate = _components(m1.BASELINE_AGENT)
        self.agents = {m1.content_hash(self.seed_candidate): m1.BASELINE_AGENT}
        self.attempts = 0
        self.generations = []
        self.failure = None

    def evaluate(self, batch, candidate, capture_traces=False):
        from gepa import EvaluationBatch

        if self.failure is not None:
            raise self.failure
        if any(name not in {task.name for task in self.train + self.selection} for name in batch) or (
            capture_traces and any(name not in {task.name for task in self.train} for name in batch)
        ):
            raise m1.CampaignBlocked("GEPA can capture traces only for registered development episodes")
        agent = self.agents.get(m1.content_hash(candidate))
        if agent is None:
            raise m1.CampaignBlocked("GEPA candidate must come from A0 or a validated researcher revision")
        records = [self.episodes.run(name, agent) for name in batch]
        # Invalid runs must sort below valid zeros while their unchanged M1 scores remain in the journal.
        scores = [self.score(record) for record in records]
        return EvaluationBatch([r["event_id"] for r in records], scores, records if capture_traces else None)

    def score(self, record):
        return record["research_score"]["research_score"] if record["all_valid"] and record["all_comparable"] else -1.0

    def batch_evaluate(self, items):
        # GEPA's default batch method also requests traces on post-mutation validation.
        train = {task.name for task in self.train}
        return [self.evaluate(batch, candidate, capture_traces=set(batch) <= train) for candidate, batch in items]

    def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
        return {key: eval_batch.trajectories for key in components_to_update}

    def reflect(self, candidate, reflective_dataset, components_to_update):
        from gepa.proposer.reflective_mutation.reflection_lm import ReflectionProposal

        if self.failure is not None or self.attempts >= self.budget.challengers:
            return ReflectionProposal({}), self
        self.attempts += 1
        try:
            agent = self.agents[m1.content_hash(candidate)]
            revision = self.episodes.revise(
                agent, list(reflective_dataset["instruction"]), attempt=self.attempts,
                reflective=self.reflection == "reflective",
            )
            child = _track_revision(
                self.episodes.journal, revision, self.agents, attempt=self.attempts,
                generation=len(self.generations) + 1, record_event=self.record_event,
            )
            return ReflectionProposal({} if child is None else _components(child)), self
        except Exception as exc:
            # GEPA can retry reflection exceptions. Latch failures before any further reflection or evaluation.
            self.failure = exc
            return ReflectionProposal({}), self

    def on_iteration_end(self, event):
        state = event["state"]
        result = {
            "generation": len(self.generations) + 1, "reflection_attempts_so_far": self.attempts,
            "accepted": event["proposal_accepted"], "metric_calls_so_far": state.total_num_evals,
            "candidate_count": len(state.program_candidates),
            "best_selection_fitness": max(state.program_full_scores_val_set),
        }
        if self.failure is None:
            result.update(self.episodes.progress())
        self.generations.append(result)
        write = self.episodes.journal.append if self.record_event is None else self.record_event
        write("gepa_generation", result)

    def optimize(self, seed):
        from gepa import optimize
        from gepa.strategies.proposal_sampling import IndependentSampling

        result = optimize(
            seed_candidate=self.seed_candidate, adapter=self, trainset=[task.name for task in self.train],
            valset=[task.name for task in self.selection], reflection_strategy=self,
            module_selector="all", reflection_minibatch_size=len(self.train),
            candidate_selection_strategy="pareto", sampling_strategy=IndependentSampling(self.budget.mutations),
            max_metric_calls=len(self.selection) + self.budget.challengers * (2 * len(self.train) + len(self.selection)),
            seed=seed, stop_callbacks=lambda _: self.failure is not None or len(self.generations) >= self.budget.generations,
            skip_perfect_score=False, cache_evaluation=False, logger=self, callbacks=[self],
        )
        if self.failure is not None:
            raise self.failure
        if len(self.generations) != self.budget.generations or self.attempts != self.budget.challengers:
            raise m1.CampaignBlocked("GEPA did not complete its reserved generation and mutation schedule")
        challenger = self.agents[m1.content_hash(result.best_candidate)]
        best = m1.BASELINE_AGENT
        gate = {"decision": "retain", "reason": "no_challenger_selected"}
        if challenger != best:
            reference = _selection_record(self.episodes.evaluate(best, self.selection))
            selected = _selection_record(self.episodes.evaluate(challenger, self.selection))
            gate = m1.decide_acceptance(reference, selected)
            if gate["decision"] == "accepted":
                best = challenger
        return best, {
            "selection": gate,
            "gepa": {
                "metric_calls": result.total_metric_calls, "candidates": result.candidates, "parents": result.parents,
                "candidate_agent_sha256": [m1.agent_hash(self.agents[m1.content_hash(c)]) for c in result.candidates],
                "validation_fitness": result.val_aggregate_scores, "best_index": result.best_idx,
                "validation_by_episode": [{task.name: scores[i] for i, task in enumerate(self.selection)}
                                          for scores in result.val_subscores],
                "pareto_front": {self.selection[key].name: sorted(front)
                                 for key, front in result.per_val_instance_best_candidates.items()},
                "generations": self.generations,
            },
        }

    def log(self, message):
        if self.record_event is None:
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
        "invalid_proposals": sum(not item["valid"] for item in proposals),
        "within_episode_duplicates": sum(item["duplicate_of"] is not None for item in proposals),
        "repeated_policies_on_episode": sum(item.get("prior_policy_attempt") is not None for item in proposals),
        "refuted_predictions": sum(
            item["valid"] and item["hypothesis_outcome"]["verdict"] == "rejected" for item in proposals
        ),
        "cached_episodes": len(journal.read("episode_reused")),
        "mutations": [event["payload"] for event in journal.read("researcher_mutation")],
        "episodes": [event["payload"] for event in journal.read("episode_completed")],
        "wall_seconds": round(elapsed, 3),
    }


def _separate_output(output, *protected):
    for directory in protected:
        if output.is_relative_to(directory) or directory.is_relative_to(output):
            raise m1.CampaignBlocked("use new output separate from the input bundles and experiment receipts")


def _worker_runtime(plan, approved_plan_sha256, worker):
    approval = plan["approval"]
    if approval is not None:
        if m1.content_hash(plan) != approved_plan_sha256 or worker is not None:
            raise m1.CampaignBlocked("paid inference requires the approved plan digest and the pinned OpenRouter worker")
        worker = invoke_openrouter
    elif worker is None:
        raise ValueError("a synthetic run requires a scripted worker")
    runtime = m1._campaign_runtime(SOURCE_ROOT, worker, {"approval": approval})
    return (_bounded_openrouter if approval is not None else worker), runtime


def _arm_runtime(runtime, prior_dispatches):
    approval = runtime.get("approval")
    if approval is None:
        return runtime
    return {**runtime, "approval": {**approval, "prior_dispatch_intents": prior_dispatches}}


def _dispatch_pacer(interval: int) -> Callable[[], None]:
    next_start = monotonic()

    def before_dispatch():
        nonlocal next_start
        wait = next_start - monotonic()
        if wait > 0:
            sleep(wait)
        next_start = monotonic() + interval

    return before_dispatch


def _run_arms(output, plan, data, tasks, repeats, worker, runtime, operate):
    digest = m1.content_hash(plan)
    output.mkdir(parents=True)
    report = {"plan": plan, "plan_sha256": digest, "arms": {}, "status": "incomplete"}
    interval = plan.get("dispatch_interval_seconds", 0)
    before_dispatch = _dispatch_pacer(interval) if interval else None
    with m1.campaign_lock(output):
        reserved_before = (plan["approval"] or {}).get("prior_dispatch_intents", 0)
        try:
            for arm in plan["arm_order"]:
                arm_runtime = _arm_runtime(runtime, reserved_before)
                dispatch_limit = plan["max_dispatches"][arm]
                journal = m1.CampaignJournal(output / arm, create_identity={
                    "plan": plan, "plan_sha256": digest, "arm": arm, "runtime": m1._runtime_identity(arm_runtime),
                })
                episodes = ResearchEpisodes(
                    journal, data, tasks=tasks, feedback=plan["feedback"], runtime=arm_runtime, worker=worker,
                    episodes_per_task=repeats, dispatch_limit=dispatch_limit,
                    before_dispatch=before_dispatch,
                )
                decision = {}
                try:
                    decision = operate(arm, episodes)
                    journal.append("comparison_arm_completed", decision)
                finally:
                    report["arms"][arm] = _arm_report(
                        journal, monotonic() - episodes.started, synthetic=plan["synthetic"],
                    ) | decision
                reserved_before += dispatch_limit
            report["status"] = "complete"
        except (m1.CampaignError, ValueError, OSError) as exc:
            report["blocker"] = str(exc)
            raise
        finally:
            (output / "report.json").write_bytes(m1.canonical_json_bytes(report))
    return report


def run_comparison(
    output: Path, data_root: Path, *, seed: int = 172, feedback: str = "enriched",
    budget: SearchBudget = SearchBudget(), reflection: str = "reflective",
    dispatch_interval_seconds: int = 0,
    approval: dict[str, Any] | None = None, approved_plan_sha256: str | None = None,
    worker: Callable | None = None,
) -> dict[str, Any]:
    plan, data = comparison_plan(data_root, seed=seed, feedback=feedback, approval=approval,
                                 budget=budget, reflection=reflection, dispatch_interval_seconds=dispatch_interval_seconds)
    output = output.resolve()
    _separate_output(output, data_root.resolve())
    worker, runtime = _worker_runtime(plan, approved_plan_sha256, worker)

    def search(arm, episodes):
        if arm == "gepa":
            champion, decision = GepaResearchAdapter(episodes, budget, reflection).optimize(seed)
        elif arm == "m1":
            champion, decision = _m1_search(episodes, budget)
        else:
            champion, rounds = m1.BASELINE_AGENT, []
            for slot in range(1, 2 + budget.challengers):
                records = episodes.evaluate(champion, SEARCH_EPISODES, repeat=True)
                summary = _selection_record(records[len(TRAIN):])
                rounds.append({"round": slot, "selection": summary, **episodes.progress()})
            decision = {"rounds": rounds}
        return decision | {"frozen_agent": champion, "frozen_agent_sha256": m1.agent_hash(champion)}

    return _run_arms(output, plan, data, SEARCH_EPISODES, 1 + budget.challengers, worker, runtime, search)
