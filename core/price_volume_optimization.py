"""Matched researcher optimization on the shared #179 episode runner."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from decimal import Decimal
from functools import partial
from pathlib import Path
from time import monotonic

import core.price_volume_agents as m1
import core.price_volume_episodes as episodes
from core.price_volume_evaluation import EPISODE_DISCOVERY, M1_PAIRED
from core.price_volume_fitness import VERSION as FITNESS_VERSION
from core.price_volume_fitness import load_distribution, reference_discovery, score_episode
from core.price_volume_gepa import ARMS, GepaResearchAdapter, SearchBudget, _m1_search, _selection_record, _versions
from core.price_volume_model import budget_reservation, invoke_openrouter
from core.price_volume_research import research_prefix_digest

VERSION = "price-volume-researcher-comparison/v2"
ARTIFACT_BYTES = 5 * 1024
ACCEPTANCE = {
    "min_distinct_independent_tasks": 4, "min_matched_draws_per_task": 2,
    "min_mean_achieved_gain_over_each_control": .001,
    "min_task_win_fraction_over_each_control": .75,
    "max_inference_cost_ratio_to_each_control": 1.25,
}
REFLECTION_TASK = (
    "Look for measured weaknesses and successes in these development experiments. Revise the researcher's "
    "instructions and notes to improve its approach on new episodes. Cite the evidence supporting your "
    "changes. Keep the episode contract, evaluator, allowed actions and objective fixed. Use transferable "
    "guidance instead of rules for specific periods or measured policies."
)
OPTIMIZER_SOURCES = (
    "core/price_volume_optimization.py", "core/price_volume_gepa.py", "core/price_volume_fitness.py",
    "scripts/researcher_comparison.py",
)


@dataclass(frozen=True)
class Task:
    name: str
    role: str
    start: str
    end: str
    data_root: str
    manifest_sha256: str
    reference: str
    provenance: str

    def spec(self, slots, draw="1"):
        return episodes.EpisodeSpec(self.start, self.end, "multi-step", slots, draw, self.role)


def _task_plan(tasks, output, slots, standard_draws, baseline_draws, *, independent):
    roles = {"independent"} if independent else {"development", "selection"}
    if {task.role for task in tasks} != roles or len({task.name for task in tasks}) != len(tasks):
        raise ValueError("register distinct task names and all required task roles")
    timeline = sorted(tasks, key=lambda task: task.start)
    if any(left.end >= right.start for left, right in zip(timeline, timeline[1:], strict=False)):
        raise ValueError("task windows must be disjoint")
    if not independent and max(task.end for task in tasks if task.role == "development") >= min(
        task.start for task in tasks if task.role == "selection"
    ):
        raise ValueError("all selection tasks must follow development")
    registrations, references = {}, {}
    previous = None
    for task in timeline:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", task.name) or not task.provenance.strip():
            raise ValueError("each task requires a safe name and a data provenance statement")
        spec = task.spec(slots)
        data_root = Path(task.data_root).resolve()
        reference_path = Path(task.reference).resolve()
        if any(path.is_relative_to(output) or output.is_relative_to(path) for path in (
            data_root, reference_path,
        )):
            raise ValueError("output must be separate from all assessor files and market inputs")
        if m1.file_hash(data_root / "bundle_manifest.json") != task.manifest_sha256:
            raise m1.CampaignBlocked(f"market manifest changed for {task.name}")
        market, scope = episodes._measurements(data_root, spec)
        if not independent and previous is not None and (
            research_prefix_digest(market, previous["panel"]["end"]) != previous["data"]["prefix_sha256"]
        ):
            raise m1.CampaignBlocked(f"overlapping observations disagree before {task.name}")
        previous = scope
        reference = json.loads(reference_path.read_bytes())
        load_distribution(reference)
        if (
            reference["measurement_scope_sha256"] != m1.content_hash(scope)
            or reference["strategy_profile"] != M1_PAIRED.pin() or reference["researcher_profile"] != EPISODE_DISCOVERY.pin()
            or reference["mode"] != "multi-step" or reference["slots"] != slots
        ):
            raise ValueError(f"frozen reference does not match {task.name}")
        registrations[task.name] = {
            **asdict(task), "data_root": str(data_root), "reference": str(reference_path),
            "measurement_scope": scope, "reference_sha256": reference["reference_sha256"],
            "draws": [str(draw) for draw in range(1, baseline_draws + 1)], "optimizer_draws": standard_draws,
        }
        references[task.name] = reference
    return registrations, references


def _budget(approval, reflect_tokens, proposals, reflections):
    if approval is None:
        return None, None, None
    if not approval.get("model_snapshot") or approval.get("provider") != "openrouter":
        raise ValueError("comparison requires a dated OpenRouter snapshot and an exact provider")
    if approval.get("prior_dispatch_intents", 0) or type(reflect_tokens) is not int or not 16 <= reflect_tokens <= 32_768:
        raise ValueError("use a fresh comparison budget with a bounded reflection allowance")
    reflection = {**approval, "output_tokens_per_call": reflect_tokens}
    proposal_reserve = budget_reservation(approval, 0)
    reflection_reserve = budget_reservation(reflection, 0) if reflections else None
    input_tokens = proposals * proposal_reserve["input_tokens"]
    output_tokens = proposals * proposal_reserve["output_tokens"]
    cost = proposals * Decimal(proposal_reserve["cost_upper_bound_usd"])
    if reflections:
        input_tokens += reflections * reflection_reserve["input_tokens"]
        output_tokens += reflections * reflection_reserve["output_tokens"]
        cost += reflections * Decimal(reflection_reserve["cost_upper_bound_usd"])
    seconds = (proposals + reflections) * approval["seconds_per_call"]
    if input_tokens + output_tokens > approval["total_tokens"] or cost > Decimal(approval["total_usd"]) or seconds > approval["total_worker_seconds"]:
        raise m1.CampaignBlocked("the comparison exceeds the aggregate approved reservation")
    return approval, reflection if reflections else None, {
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens, "cost_usd": str(cost), "worker_seconds": seconds,
    }


def comparison_plan(
    output: Path, tasks: list[Task], *, slots: int, budget: SearchBudget, draws: int, seed: int = 172,
    approval=None, reflection_tokens=8192, frozen=None, recovery=None,
):
    output = output.resolve()
    if output == episodes.ROOT or output == episodes.ROOT.parent:
        raise ValueError("choose a dedicated comparison output directory")
    if slots not in (3, 5) or type(draws) is not int or not 1 <= draws <= 4:
        raise ValueError("choose three or five slots, and one to four draws per candidate and task")
    if budget.challengers > 4:
        raise ValueError("the comparison supports at most four planned rewrites per optimizer")
    independent = frozen is not None
    if recovery is not None and independent:
        raise ValueError("recover the historical candidates before planning independent evaluation")
    if recovery:
        source = Path(recovery["source"])
        if output.is_relative_to(source) or source.is_relative_to(output):
            raise ValueError("use a separate output directory for recovery")
    if independent:
        if slots != frozen["slots"] or frozen["synthetic"] != (approval is None):
            raise ValueError("independent evaluation must use the frozen search's episode length and inference treatment")
        settings = ("provider", "model", "model_snapshot", "endpoint", "output_tokens_per_call", "seconds_per_call")
        if approval and any(approval[key] != frozen["proposal_approval"][key] for key in settings):
            raise ValueError("independent evaluation must use the frozen search's model, route and per-call settings")
    baseline_draws = draws if independent or recovery else draws * (1 + budget.challengers)
    registered, references = _task_plan(tasks, output, slots, draws, baseline_draws, independent=independent)
    if approval is not None and any(task["measurement_scope"]["data"]["synthetic"] for task in registered.values()):
        raise ValueError("the OpenRouter comparison requires historical task inputs")
    if recovery:
        _check_recovery_plan(recovery, registered, slots, draws, approval)
    arms = ("gepa",) if recovery else ARMS
    episode_limit = len(tasks) * baseline_draws * (len(recovery["candidates"]) if recovery else 1)
    proposal_limit = episode_limit * slots
    reflection_limit = 0 if independent or recovery else budget.challengers
    proposal_approval, reflection_approval, reservation = _budget(
        approval, reflection_tokens, len(arms) * proposal_limit, 2 * reflection_limit,
    )
    plan = {
        "version": VERSION, "stage": "independent" if independent else "gepa-recovery" if recovery else "search",
        "tasks": registered, "slots": slots, "output": str(output), "seed": seed,
        "budget": None if independent or recovery else asdict(budget), "draws_per_candidate": draws,
        "baseline_draws": baseline_draws, "conventional_search": {"provider_calls": 0, "reference_fitness": FITNESS_VERSION},
        "memory": "off", "parent_access": "multi-step", "strategy_profile": M1_PAIRED.pin(),
        "researcher_profile": EPISODE_DISCOVERY.pin(), "a0_sha256": m1.agent_hash(m1.BASELINE_AGENT),
        "researcher_byte_budget": ARTIFACT_BYTES, "experiment_contract": episodes.ATTRIBUTION_CONTRACT,
        "episode_source_hashes": episodes._source_hashes(),
        "optimizer_source_hashes": {name: m1.file_hash(episodes.ROOT / name) for name in OPTIMIZER_SOURCES},
        "runtime": _versions(), "arm_order": list(arms), "acceptance": ACCEPTANCE,
        "proposal_approval": proposal_approval, "reflection_approval": reflection_approval,
        "inference": {
            "reasoning_effort": "medium" if approval else "scripted",
            "sampling": "pinned OpenRouter transport with provider-default temperature",
            "route_policy": "one endpoint, fallback disabled", "max_attempts_per_dispatch": 1,
            "proposal_output_tokens_per_call": None if not approval else approval["output_tokens_per_call"],
            "reflection_output_tokens_per_call": None if not reflection_approval else reflection_tokens,
        },
        "per_arm_maximums": {
            arm: {"episodes": episode_limit, "proposals": proposal_limit,
                  "reflections": 0 if arm == "a0" else reflection_limit, "scenarios": 2 * (slots + 1) * episode_limit}
            for arm in arms
        },
        "aggregate_reservation": reservation,
        "missing_rule": "stop matched campaign on noncomparable measurements or uncertain/unmetered provider outcome",
        "optimizer_selection": "shared reference-win scalar; frozen M1 score-gain and token gates applied to that scalar",
        "frozen_search": frozen,
        "recovery": recovery,
    }
    return {**plan, "plan_sha256": m1.content_hash(plan)}, references


def _reflection_summary(task, draw, row):
    comparison = row["p0_score"]
    parent = row["parent_score"]
    return {
        "evidence_id": f"{task}:{draw}:{row['experiment_id']}",
        "status": row["status"], "reason": row["reason"],
        "parent_policy_hash": row["parent_policy_hash"], "actual_change": row["actual_change"],
        "candidate_settings": row["candidate_policy"], "grounding": row["grounding"],
        "hypothesis_outcome": row["hypothesis_outcome"],
        "compared_with_parent": None if parent is None else {
            "signed_worst_cagr_gain": parent["signed_worst_cagr_gain"],
            "max_drawdown_violation": parent["max_drawdown_violation"],
        },
        "compared_with_p0": None if comparison is None else {
            "signed_worst_cagr_gain": comparison["signed_worst_cagr_gain"],
            "max_drawdown_violation": comparison["max_drawdown_violation"],
            "achieved_m1_gain": comparison["legacy_m1_utility"],
        },
    }


def _trajectory(report, fitness):
    evaluation = report["researcher_evaluation"]
    rows = report["experiments"]
    return {
        "status": report["status"], "episode_sha256": report["identity"]["episode_sha256"],
        "researcher_sha256": report["identity"]["researcher_artifact_sha256"],
        "fitness": fitness, "discovery": evaluation, "resources": report["resources"],
        "interruptions": report["interruptions"],
        "voluntary_measured_parents": sum(
            row["status"] == "valid" and row["parent_policy_hash"] != episodes.P0_HASH for row in rows
        ),
        "prior_parent_opportunities": sum(any(prior["status"] == "valid" for prior in rows[:index])
                                          for index in range(len(rows))),
        "refuted_predictions": sum(row["hypothesis_outcome"]["verdict"] == "rejected" for row in rows),
        "grounding_flags": sum(bool(row["grounding"] and row["grounding"]["flags"]) for row in rows),
    }


class SharedResearchEpisodes:
    """Evaluate each candidate/draw once, with optimizer and task evidence isolated."""

    def __init__(self, arm, journal, plan, references, worker, reflection_worker):
        self.arm, self.journal, self.plan = arm, journal, plan
        self.references, self.worker, self.reflection_worker = references, worker, reflection_worker
        self.reports, self.observations, self.revision_usage = {}, {}, []
        self.limits = plan["per_arm_maximums"][arm]
        self.runtime = None
        self.tasks = {name: Task(**{key: row[key] for key in Task.__dataclass_fields__}) for name, row in plan["tasks"].items()}

    def record(self, kind, row):
        identifier = row.get("attempt", row.get("generation"))
        episodes._record_once(self.journal, kind, str(identifier), row)

    def run(self, panel, agent):
        if panel not in self.tasks:
            raise m1.CampaignBlocked("episode is outside the authorized task manifest")
        key = panel, m1.agent_hash(agent)
        if key not in self.observations:
            task = self.tasks[panel]
            draws = self.plan["tasks"][panel]["optimizer_draws"]
            reports = [self.run_draw(task, agent, str(draw)) for draw in range(1, draws + 1)]
            self.observations[key] = {
                "event_id": f"{panel}:{key[1]}", "panel": panel, "agent_hash": key[1],
                "all_valid": all(report["discovery"]["proposal_counts"]["invalid"] == 0 for report, _ in reports),
                "all_comparable": True,
                "research_score": {"research_score": sum(report["fitness"]["fitness"] for report, _ in reports) / draws},
                "usage": m1._usage_totals({"usage": report["resources"]["model"]["known_tokens"]} for report, _ in reports),
                "proposal_summaries": [summary for _, summaries in reports for summary in summaries],
            }
        return self.observations[key]

    def run_draw(self, task, agent, draw):
        artifact = episodes.ResearcherArtifact.from_agent(agent)
        location = Path(self.plan["output"]) / self.arm / artifact.sha256 / task.name / draw
        episode_id = f"{artifact.sha256}:{task.name}:{draw}"
        if episode_id not in self.reports and len(self.reports) >= self.limits["episodes"]:
            raise m1.CampaignBlocked("arm episode budget exhausted")
        report = episodes.run_episode(
            location, data_root=Path(task.data_root), spec=task.spec(self.plan["slots"], draw),
            worker=self.worker, researcher=artifact, researcher_id=self.plan["plan_sha256"],
            researcher_byte_budget=self.plan["researcher_byte_budget"],
            approval=self.plan["proposal_approval"], approved_plan=self.plan,
            comparison_task=task.name, comparison_arm=self.arm,
        )
        result = score_episode(report, self.references[task.name])
        trajectory = _trajectory(report, result)
        self.reports[episode_id] = {"task": task.name, "draw": draw, **trajectory}
        if result["status"] == "missing" or trajectory["resources"]["model"]["unknown_cost_calls"]:
            raise m1.CampaignBlocked(f"{self.arm}/{task.name}/{draw} has an incomplete measurement or dispatch")
        summaries = [
            _reflection_summary(task.name, draw, row) for row in report["experiments"] if task.role == "development"
        ]
        return trajectory, summaries

    def evaluate(self, agent, tasks):
        return [self.run(task.name, agent) for task in tasks]

    def revise(self, agent, development, *, attempt, reflective=False):
        if {row["panel"] for row in development} != {task.name for task in self.tasks.values() if task.role == "development"}:
            raise m1.CampaignBlocked("revision evidence must come from the registered development tasks")
        if self.runtime is None:
            self.runtime = m1._campaign_runtime(episodes.ROOT, self.reflection_worker, {"approval": self.plan["reflection_approval"]})
        revision = m1._revision_call(
            self.journal, agent=agent, generation=attempt, active_record={"development": development},
            selection_verdict={"decision": "development_evidence"}, runtime=self.runtime,
            worker=self.reflection_worker, dispatch=partial(m1._dispatch_once, comparison_limit=self.limits["reflections"]),
            revision_task=REFLECTION_TASK if reflective else None, fit_development=True,
            artifact_byte_budget=self.plan["researcher_byte_budget"],
        )
        self.revision_usage.append(revision["usage"])
        child = revision["candidate_agent"]
        if child is not None and len(m1.canonical_json_bytes(child)) > self.plan["researcher_byte_budget"]:
            return {**revision, "candidate_agent": None, "candidate_agent_hash": None,
                    "valid": False, "reason": "artifact_exceeds_shared_request_allowance"}
        return revision

    def progress(self):
        reports = [row["resources"] for row in self.reports.values()]
        return {
            "episodes_so_far": len(reports), "scenario_backtests_so_far": sum(r["executed_scenario_backtests"] for r in reports),
            "dispatches_so_far": len(self.revision_usage) + sum(r["model"]["dispatches"] for r in reports),
            "tokens_so_far": m1._usage_totals(
                [{"usage": row} for row in self.revision_usage] + [{"usage": r["model"]["known_tokens"]} for r in reports]
            ),
        }

    def resource_report(self, *, paid):
        reflected = episodes._worker_usage(self.journal, "openrouter" if paid else "scripted_worker")
        proposals = [report["resources"]["model"] for report in self.reports.values()]
        meters = [reflected, *proposals]
        return {
            "proposal_dispatches": sum(row["dispatches"] for row in proposals),
            "reflection_dispatches": reflected["dispatches"],
            "provider_dispatch_intents": sum(row["provider_dispatch_intents"] for row in meters),
            "metered_tokens": m1._usage_totals([{"usage": row["known_tokens"]} for row in meters]),
            "unknown_token_calls": sum(row["unknown_token_calls"] for row in meters),
            "metered_cost_usd": str(sum(Decimal(row["known_cost_usd"]) for row in meters)),
            "unknown_cost_calls": sum(row["unknown_cost_calls"] for row in meters),
            "metered_worker_seconds": sum(row["known_worker_seconds"] for row in meters),
            "executed_scenario_backtests": self.progress()["scenario_backtests_so_far"],
            "cached_scenario_backtests": sum(row["resources"]["cached_scenario_backtests"] for row in self.reports.values()),
            "reflection_meter": reflected,
        }


class SharedGepaAdapter(GepaResearchAdapter):
    def score(self, record):
        # Missing comparisons halt in the episode service. A settled researcher failure earns a real zero.
        return record["research_score"]["research_score"]


def _recover_gepa(service, train, selection):
    recovery = service.plan["recovery"]

    def incumbent(tasks):
        records = []
        for task in tasks:
            row = recovery["incumbent_episodes"][task.name]
            records.append({
                "all_valid": row["discovery"]["proposal_counts"]["invalid"] == 0,
                "all_comparable": row["fitness"]["fitness"] is not None,
                "research_score": {"research_score": row["fitness"]["fitness"]},
                "usage": row["resources"]["model"]["known_tokens"],
            })
        return _selection_record(records)

    development, validation = incumbent(train), incumbent(selection)
    baseline_development = development["research_score"]["research_score"]
    baseline_selection = validation["research_score"]["research_score"]
    best, best_score = m1.BASELINE_AGENT, baseline_selection
    history = []
    for candidate in recovery["candidates"]:
        agent = candidate["agent"]
        observed_dev = _selection_record(service.evaluate(agent, train))["research_score"]["research_score"]
        observed_selection = _selection_record(service.evaluate(agent, selection))
        decision = m1.decide_acceptance(validation, observed_selection)
        selection_score = observed_selection["research_score"]["research_score"]
        eligible = observed_dev > baseline_development and decision["decision"] == "accepted"
        if eligible and selection_score > best_score:
            best, best_score = agent, selection_score
        evidence = {
            "attempt": candidate["attempt"], "candidate_sha256": candidate["sha256"],
            "development_fitness": observed_dev, "selection_fitness": selection_score,
            "improved_development": observed_dev > baseline_development,
            "selection_gate": decision, "eligible": eligible,
        }
        service.record("recovered_candidate_evaluated", evidence)
        history.append(evidence)
    return best, {
        "recovery": {"incumbent_development_fitness": baseline_development,
                     "incumbent_selection_fitness": baseline_selection, "candidates": history},
        "selection": {"decision": "retain" if best == m1.BASELINE_AGENT else "accepted",
                      "reference_fitness": best_score},
    }


def _run_arm(service, budget, frozen):
    if frozen is not None:
        agent = frozen["researchers"][service.arm]
        for task in service.tasks.values():
            for draw in service.plan["tasks"][task.name]["draws"]:
                service.run_draw(task, agent, draw)
        return agent, {}
    train = tuple(task for task in service.tasks.values() if task.role == "development")
    selection = tuple(task for task in service.tasks.values() if task.role == "selection")
    if service.plan.get("recovery"):
        return _recover_gepa(service, train, selection)
    if service.arm == "a0":
        for task in (*train, *selection):
            for draw in service.plan["tasks"][task.name]["draws"]:
                service.run_draw(task, m1.BASELINE_AGENT, draw)
        return m1.BASELINE_AGENT, {}
    if service.arm == "m1":
        return _m1_search(service, budget, train=train, selection_tasks=selection, record_event=service.record)
    return SharedGepaAdapter(service, budget, train=train, selection=selection, record_event=service.record).optimize(service.plan["seed"])


def _independent_result(arms, *, paid):
    by_arm = {arm: {(row["task"], row["draw"]): row["discovery"]["best_eligible_m1_gain"]
                   for row in outcome["episodes"].values()} for arm, outcome in arms.items()}
    keys = set(by_arm["a0"])
    if any(set(scores) != keys or any(value is None for value in scores.values()) for scores in by_arm.values()):
        return {"recommendation": "inconclusive", "reason": "incomplete independent comparisons"}
    ordered_keys = sorted(keys)
    tasks = {task for task, _ in ordered_keys}
    mean = {arm: sum(scores[key] for key in ordered_keys) / len(keys) for arm, scores in by_arm.items()}
    differences = {
        arm: {task: sum(by_arm["gepa"][key] - by_arm[arm][key] for key in ordered_keys if key[0] == task)
              / sum(key[0] == task for key in keys) for task in sorted(tasks)}
        for arm in ("a0", "m1")
    }
    passes = (
        paid and len(tasks) >= ACCEPTANCE["min_distinct_independent_tasks"]
        and all(sum(key[0] == task for key in keys) >= ACCEPTANCE["min_matched_draws_per_task"] for task in tasks)
        and all(
            arms["gepa"]["researcher_sha256"] != arms[arm]["researcher_sha256"]
            and mean["gepa"] - mean[arm] >= ACCEPTANCE["min_mean_achieved_gain_over_each_control"]
            and sum(gain > 0 for gain in differences[arm].values()) / len(tasks) >= ACCEPTANCE["min_task_win_fraction_over_each_control"]
            and Decimal(arms["gepa"]["resources"]["metered_cost_usd"])
            <= Decimal(str(ACCEPTANCE["max_inference_cost_ratio_to_each_control"])) * Decimal(arms[arm]["resources"]["metered_cost_usd"])
            for arm in differences
        )
    )
    return {
        "mean_achieved_m1_gain": mean, "per_task_gepa_achieved_gain_delta": differences,
        "recommendation": "review adoption" if passes else "inconclusive",
        "acceptance_criteria_met": passes,
    }


def run_comparison(plan, references, *, approved_sha256=None, worker=None, reflection_worker=None):
    paid = plan["proposal_approval"] is not None
    digest = plan["plan_sha256"]
    if digest != m1.content_hash({key: value for key, value in plan.items() if key != "plan_sha256"}):
        raise m1.CampaignBlocked("comparison plan was modified")
    if paid:
        if approved_sha256 != digest or worker is not None or reflection_worker is not None:
            raise m1.CampaignBlocked("real OpenRouter execution requires separate approval of this exact plan")
        worker = reflection_worker = invoke_openrouter
    elif worker is None or worker is invoke_openrouter:
        raise ValueError("offline execution requires an injected offline worker")
    if (
        plan["episode_source_hashes"] != episodes._source_hashes()
        or plan["optimizer_source_hashes"] != {name: m1.file_hash(episodes.ROOT / name) for name in OPTIMIZER_SOURCES}
        or plan["runtime"] != _versions()
    ):
        raise m1.CampaignBlocked("approved comparison source or runtime changed")
    if set(references) != set(plan["tasks"]):
        raise m1.CampaignBlocked("reference distribution changed after the plan was frozen")
    for name, reference in references.items():
        load_distribution(reference)
        if plan["tasks"][name]["reference_sha256"] != reference["reference_sha256"]:
            raise m1.CampaignBlocked("reference distribution changed after the plan was frozen")
    frozen = plan["frozen_search"]
    budget = SearchBudget(**plan["budget"]) if plan["budget"] else None
    output = Path(plan["output"])
    started = monotonic()
    with m1.campaign_lock(output):
        journal = _journal(output / "controller", plan)
        saved = journal.find("comparison_completed", "event_id", "complete")
        if saved:
            report = saved[0]["payload"]["report"]
            _save_report(output, report)
            return report
        arms, interruption = {}, None
        for arm in plan["arm_order"]:
            service = SharedResearchEpisodes(
                arm, _journal(output / arm / "optimizer", {"plan_sha256": digest, "arm": arm}),
                plan, references, worker, reflection_worker or worker,
            )
            try:
                agent, details = _run_arm(service, budget, frozen)
                arms[arm] = {
                    **details, "status": "complete", "researcher": agent, "researcher_sha256": m1.agent_hash(agent),
                    "episodes": service.reports, "resources": service.resource_report(paid=paid),
                }
            except (m1.CampaignBlocked, m1.UncertainDispatch, KeyboardInterrupt) as exc:
                interruption = str(exc) or "operator_interrupted"
                arms[arm] = {"status": "interrupted", "episodes": service.reports, "resources": service.resource_report(paid=paid)}
                break
        elapsed = round(monotonic() - started, 3) if paid else None
        past = journal.read("comparison_interrupted")
        report = {
            "plan": plan, "status": "complete" if interruption is None else "interrupted", "arms": arms,
            "interruption": interruption, "wall_seconds_this_invocation": elapsed,
            "conventional_reference": {
                name: {**reference_discovery(reference), "reference_sha256": reference["reference_sha256"],
                       "provider_dispatches": 0, "scenario_allowance_per_draw": reference["scenario_backtests_per_trajectory"]}
                for name, reference in references.items()
            },
            "known_wall_seconds_all_invocations": (
                round(elapsed + sum(event["payload"]["wall_seconds"] for event in past), 3) if paid else None
            ),
        }
        if interruption is None:
            if frozen:
                report["independent_result"] = _independent_result(arms, paid=paid)
            episodes._record_once(journal, "comparison_completed", "complete", {"report": report})
        elif paid:
            journal.append("comparison_interrupted", {"reason": interruption, "wall_seconds": elapsed})
        _save_report(output, report)
        return report


def _save_report(output, report):
    temporary = output / ".report.json.tmp"
    temporary.write_bytes(m1.canonical_json_bytes(report))
    temporary.replace(output / "report.json")


def _journal(path, identity):
    if not (path / "events.sqlite3").is_file():
        return m1.CampaignJournal(path, create_identity=identity)
    journal = m1.CampaignJournal(path)
    if m1.content_hash(journal.read("campaign_started")[0]["payload"]["identity"]) != m1.content_hash(identity):
        raise m1.CampaignBlocked("comparison journal identity changed")
    return journal


def _completed_comparison(search: Path):
    journal = m1.CampaignJournal(search / "controller")
    records = journal.find("comparison_completed", "event_id", "complete")
    if len(records) != 1:
        raise m1.CampaignBlocked("a completed, frozen comparison is required")
    report = records[0]["payload"]["report"]
    plan = report["plan"]
    if (
        report["status"] != "complete"
        or m1.content_hash(plan) != m1.content_hash(journal.read("campaign_started")[0]["payload"]["identity"])
        or plan["plan_sha256"] != m1.content_hash({key: value for key, value in plan.items() if key != "plan_sha256"})
    ):
        raise m1.CampaignBlocked("incomplete optimizer freeze")
    return report


def _frozen_researchers(report):
    arms = report["arms"]
    stage = report["plan"]["stage"]
    if stage == "search" and set(arms) == set(ARMS):
        researchers = {arm: row["researcher"] for arm, row in arms.items()}
    elif stage == "gepa-recovery" and set(arms) == {"gepa"}:
        researchers = report["plan"]["recovery"]["controls"] | {"gepa": arms["gepa"]["researcher"]}
    else:
        raise m1.CampaignBlocked("incomplete optimizer freeze")
    if any(episodes.ResearcherArtifact.from_agent(researchers[arm]).sha256 != row["researcher_sha256"]
           for arm, row in arms.items()) or researchers["a0"] != m1.BASELINE_AGENT:
        raise m1.CampaignBlocked("frozen researcher identity is invalid")
    return researchers


def load_gepa_recovery(search: Path):
    search = search.resolve()
    report = _completed_comparison(search)
    plan = report["plan"]
    frozen = _frozen_researchers(report)
    if plan["stage"] != "search" or not plan["proposal_approval"] or frozen["gepa"] != m1.BASELINE_AGENT:
        raise m1.CampaignBlocked("GEPA recovery requires a completed paid search that retained A0")
    incumbent = {row["task"]: row for row in report["arms"]["gepa"]["episodes"].values()}
    if (
        set(incumbent) != set(plan["tasks"]) or len(report["arms"]["gepa"]["episodes"]) != len(incumbent)
        or any(row["status"] != "complete" or row["draw"] != "1" or row["researcher_sha256"] != plan["a0_sha256"]
               or row["fitness"]["fitness"] is None or row["resources"]["model"]["unknown_token_calls"]
               or row["resources"]["model"]["unknown_cost_calls"] for row in incumbent.values())
    ):
        raise m1.CampaignBlocked("recovery requires a complete metered GEPA incumbent draw on each task")

    journal = m1.CampaignJournal(search / "gepa" / "optimizer")
    if journal.read("campaign_started")[0]["payload"]["identity"] != {"plan_sha256": plan["plan_sha256"], "arm": "gepa"}:
        raise m1.CampaignBlocked("GEPA reflection receipts do not belong to the source plan")
    candidates = []
    for event in journal.read("researcher_mutation"):
        mutation = event["payload"]
        if mutation["reason"] != "artifact_exceeds_shared_request_allowance":
            continue
        call_id = mutation["call_id"]
        settled, _, intent = m1._call_events(journal, call_id)
        revisions = journal.find("agent_revision", "event_id", call_id)
        if settled is None or intent is None or len(revisions) != 1:
            raise m1.CampaignBlocked("missing settled recovery receipt")
        known, request = settled["result"], intent["request"]
        revision = revisions[0]["payload"]["revision"]
        m1._require_metered_result(known, call_id)
        if (
            known["status"] != "complete" or intent["agent_hash"] != plan["a0_sha256"]
            or not revision["valid"] or revision["request_sha256"] != m1.content_hash(request)
            or request["phase"] != "self_revision" or known.get("provider_cost_usd") is None
            or not set(request["evidence_ids"]) <= {
                f"{name}:1:experiment:{slot}" for name, task in plan["tasks"].items() if task["role"] == "development"
                for slot in range(1, plan["slots"] + 1)
            }
        ):
            raise m1.CampaignBlocked("untrusted recovery reflection or non-development evidence")
        agent = m1.validate_agent_revision(known["response"], parent=m1.BASELINE_AGENT,
                                           evidence_ids=frozenset(request["evidence_ids"]))
        artifact = episodes.ResearcherArtifact.from_agent(agent)
        if (
            revision["candidate_agent"] != agent or revision["candidate_agent_hash"] != artifact.sha256
            or not plan["researcher_byte_budget"] < len(artifact.contents) <= ARTIFACT_BYTES
        ):
            raise m1.CampaignBlocked("recovered artifact identity or size is incompatible")
        candidates.append({"attempt": mutation["attempt"], "agent": agent, "sha256": artifact.sha256,
                           "serialized_bytes": len(artifact.contents), "source_call_id": call_id})
    if not candidates or len({item["sha256"] for item in candidates}) != len(candidates):
        raise m1.CampaignBlocked("recovery requires distinct oversized GEPA rewrites")
    return {
        "source": str(search), "source_plan_sha256": plan["plan_sha256"], "source_report_sha256": m1.content_hash(report),
        "slots": plan["slots"], "tasks": plan["tasks"], "source_approval": plan["proposal_approval"],
        "candidates": candidates, "incumbent_episodes": incumbent, "controls": {arm: frozen[arm] for arm in ("a0", "m1")},
    }


def _check_recovery_plan(recovery, registered, slots, draws, approval):
    previous = recovery["tasks"]
    if slots != recovery["slots"] or draws != 1 or set(registered) != set(previous):
        raise ValueError("recovery must use one draw on each original task with the original slot count")
    for name, task in registered.items():
        if any(task[key] != previous[name][key] for key in ("measurement_scope", "reference_sha256")):
            raise ValueError("recovery requires the frozen measurements and reference bank")
    source = recovery["source_approval"]
    model_settings = ("provider", "model", "model_snapshot", "endpoint", "input_tokens_per_call", "output_tokens_per_call",
                      "seconds_per_call", "input_usd_per_million", "output_usd_per_million")
    if approval is not None and any(approval[key] != source[key] for key in model_settings):
        raise ValueError("recovery must use the original model, route, prices and per-call settings")


def load_frozen_search(search: Path):
    report = _completed_comparison(search)
    plan = report["plan"]
    return {
        "plan_sha256": plan["plan_sha256"], "researchers": _frozen_researchers(report),
        "slots": plan["slots"], "proposal_approval": plan["proposal_approval"],
        "synthetic": all(task["measurement_scope"]["data"]["synthetic"] for task in plan["tasks"].values()),
    }
