import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.price_volume_agents as m1
import core.price_volume_episodes as episodes
from core.price_volume_evaluation import EPISODE_DISCOVERY, M1_PAIRED
from core.price_volume_fitness import VERSION, qualify, score_episode
from core.price_volume_optimization import (
    ARTIFACT_BYTES, SharedResearchEpisodes, _budget, _independent_result, _recover_gepa, load_frozen_search,
    load_gepa_recovery, run_comparison,
)
from scripts.price_volume_episode_demo import END, START, prepare_fixture, scripted_worker
from scripts.researcher_comparison import demonstrate


def _fitness_fixture():
    scope = {"panel": "known-answer"}
    body = {
        "version": VERSION, "measurement_scope_sha256": m1.content_hash(scope), "grid_sha256": "test",
        "strategy_profile": M1_PAIRED.pin(), "researcher_profile": EPISODE_DISCOVERY.pin(),
        "mode": "multi-step", "slots": 3,
        "distribution": [
            {"key": [1, -.01, .05], "weight": [1, 3], "m1_gain": 0},
            {"key": [2, 0, -.04], "weight": [1, 3], "m1_gain": 0},
            {"key": [2, 0, -.01], "weight": [1, 3], "m1_gain": 0},
        ],
    }
    reference = {**body, "reference_sha256": m1.content_hash(body)}
    report = {
        "identity": {"measurement_scope": scope, "strategy_profile": M1_PAIRED.pin(),
                     "researcher_profile": EPISODE_DISCOVERY.pin(), "spec": {"mode": "multi-step", "slots": 3}},
        "status": "complete",
        "researcher_evaluation": {
            "comparable": True, "best_eligible_m1_gain": 0.0, "best_observed_shadow_key": None,
            "unsettled_slots": 0, "noncomparable_measurements": 0,
        },
    }
    return reference, report


def test_reference_win_probability_exact_ties_and_m1_floor():
    reference, report = _fitness_fixture()
    observed = []
    for row in reference["distribution"]:
        report["researcher_evaluation"]["best_observed_shadow_key"] = row["key"]
        result = score_episode(report, reference)
        assert result["tie_probability"] == pytest.approx(1 / 3)
        assert result["best_eligible_m1_gain"] == 0
        observed.append(result["fitness"])
    assert observed == pytest.approx([1 / 6, 1 / 2, 5 / 6])
    qualification = qualify(reference, reference)
    assert qualification["m1_zero_probability"] == 1
    assert qualification["shadow_tie_given_two_m1_zeros"] == pytest.approx(1 / 3)
    assert qualification["max_delta_vs_alternate_bank"] == 0


def test_reference_fails_closed_on_incompatible_or_missing_measurements():
    reference, report = _fitness_fixture()
    evaluation = report["researcher_evaluation"]
    evaluation.update(comparable=False, best_eligible_m1_gain=None)
    assert score_episode(report, reference)["status"] == "settled_no_rankable_proposal"
    assert score_episode(report, reference)["fitness"] == 0
    evaluation["noncomparable_measurements"] = 1
    assert score_episode(report, reference)["status"] == "missing"
    assert score_episode(report, reference)["fitness"] is None
    evaluation["noncomparable_measurements"] = 0
    report["status"] = "interrupted"
    assert score_episode(report, reference)["fitness"] is None
    report["identity"]["spec"]["slots"] = 5
    with pytest.raises(ValueError, match="slot budget"):
        score_episode(report, reference)
    report["identity"]["spec"]["slots"] = 3
    report["identity"]["strategy_profile"] = {"profile_sha256": "changed"}
    with pytest.raises(ValueError, match="profiles"):
        score_episode(report, reference)
    edited = deepcopy(reference)
    edited["distribution"][0]["weight"] = [1, 4]
    with pytest.raises(ValueError, match="identity changed"):
        qualify(reference, edited)


def test_revised_artifact_replay_and_prior_metric_source(tmp_path):
    prefix = prepare_fixture(tmp_path / "market")
    agent = {**m1.BASELINE_AGENT, "instruction": "Test the source of the prior metric before explaining an edit.",
             "research_notes": "Large saved notes. " * 243}
    artifact = episodes.ResearcherArtifact.from_agent(agent)
    assert 4096 < len(artifact.contents) <= ARTIFACT_BYTES
    agent["instruction"] = "A later mutation"
    assert artifact.agent["instruction"] != agent["instruction"]
    calls = []

    def worker(researcher, request, **kwargs):
        assert m1.agent_hash(researcher) == artifact.sha256
        assert request["hypothesis_contract"]["rationale_max_characters"] == m1.HYPOTHESIS_RATIONALE_CHARACTERS
        assert "strictly positive" in request["hypothesis_contract"]["minimum_effect"]
        assert len(m1.canonical_json_bytes({"agent": researcher, "request": request})) <= m1.MAX_REQUEST_BYTES
        calls.append(request["proposal_index"])
        response = scripted_worker(researcher, request, **kwargs)
        if request["proposal_index"] == 2:
            reply = response["response"]
            reply["parent_policy_hash"] = reply["grounding"]["predicted_parent_policy_hash"] = episodes.P0_HASH
            reply["grounding"]["prior_metric_source_evidence_id"] = "p0:base"
        return response

    output = tmp_path / "episode"
    kwargs = {"data_root": prefix, "spec": episodes.EpisodeSpec(START, END, "multi-step", 3),
              "worker": worker, "researcher_id": "attribution-fixture", "researcher": artifact,
              "researcher_byte_budget": ARTIFACT_BYTES}
    first = episodes.run_episode(output, **kwargs)
    assert first["status"] == "complete"
    assert first["identity"]["researcher_artifact_sha256"] == artifact.sha256
    assert first["experiments"][1]["status"] == "valid"
    assert "prior_metric_source_mismatch" in first["experiments"][1]["grounding"]["flags"]
    assert first["experiments"][2]["declared_grounding"]["prior_metric_source_evidence_id"] == "experiment:2"
    assert first == episodes.run_episode(output, **kwargs)
    assert calls == [1, 2, 3]
    with pytest.raises(m1.CampaignBlocked, match="episode identity changed"):
        episodes.run_episode(output, **{**kwargs, "researcher": episodes.ResearcherArtifact.from_agent(agent)})


def test_recovery_loads_exact_settled_artifact_without_reflecting_again(tmp_path):
    baseline = m1.BASELINE_AGENT
    parent = m1.agent_hash(baseline)
    task = {"name": "dev", "role": "development", "start": START, "end": END, "data_root": "fixture",
            "reference": "fixture-reference", "manifest_sha256": "fixture", "provenance": "fixture"}
    proposal = {"proposal_approval": {"provider": "openrouter"}, "stage": "search", "a0_sha256": parent,
                "slots": 3, "tasks": {"dev": task}, "researcher_byte_budget": 4096}
    proposal["plan_sha256"] = m1.content_hash(proposal)
    controller = m1.CampaignJournal(tmp_path / "controller", create_identity=proposal)
    optimizer = m1.CampaignJournal(tmp_path / "gepa" / "optimizer", create_identity={
        "plan_sha256": proposal["plan_sha256"], "arm": "gepa",
    })
    source = {"event_id": "complete", "report": {"status": "complete", "plan": proposal, "arms": {
        arm: {"researcher": baseline, "researcher_sha256": parent} for arm in ("a0", "m1", "gepa")
    }}}
    source["report"]["arms"]["gepa"]["episodes"] = {"incumbent-dev": {
        "task": "dev", "status": "complete", "draw": "1", "researcher_sha256": parent,
        "fitness": {"fitness": .5}, "resources": {"model": {"unknown_token_calls": 0, "unknown_cost_calls": 0}},
    }}
    controller.append("comparison_completed", source)
    evidence = "dev:1:experiment:1"
    agent = {"instruction": "A revision grounded in the recorded null result.", "research_notes": "notes. " * 650,
             "parent_agent_hash": parent, "evidence_ids": [evidence], "rationale": "The measured alternative failed."}
    artifact = episodes.ResearcherArtifact.from_agent(agent)
    assert 4096 < len(artifact.contents) <= ARTIFACT_BYTES
    request = {"phase": "self_revision", "evidence_ids": [evidence]}
    usage = {"input_tokens": 100, "output_tokens": 100, "cached_input_tokens": 0}
    optimizer.append("dispatch_intent", {"call_id": "revision", "agent_hash": parent, "request": request})
    optimizer.append("worker_settled", {"call_id": "revision", "result": {
        "status": "complete", "response": agent, "usage": usage, "provider_cost_usd": "0.01",
    }})
    optimizer.append("agent_revision", {"event_id": "revision", "revision": {
        "valid": True, "candidate_agent": agent, "candidate_agent_hash": artifact.sha256,
        "request_sha256": m1.content_hash(request),
    }})
    optimizer.append("researcher_mutation", {"attempt": 1, "call_id": "revision",
                                              "reason": "artifact_exceeds_shared_request_allowance"})
    recovery = load_gepa_recovery(tmp_path)
    assert recovery["candidates"] == [{"attempt": 1, "source_call_id": "revision", "agent": agent,
                                      "sha256": artifact.sha256, "serialized_bytes": len(artifact.contents)}]
    assert len(optimizer.read("dispatch_intent")) == 1


def test_both_revision_workers_see_shared_byte_budget(tmp_path):
    journal = m1.CampaignJournal(tmp_path / "optimizer", create_identity={"fixture": True})
    evidence = "dev:1:experiment:1"
    task = {"name": "dev", "role": "development", "start": START, "end": END, "data_root": "fixture",
            "reference": "fixture-reference", "manifest_sha256": "fixture", "provenance": "fixture"}
    caps = []

    def worker(agent, request, **kwargs):
        caps.append(request["artifact_contract"]["max_serialized_utf8_bytes"])
        return {
            "status": "complete", "usage": {"input_tokens": 1, "output_tokens": 1},
            "response": {"instruction": "A measured revision.", "research_notes": "notes. " * 650,
                         "parent_agent_hash": m1.agent_hash(agent), "evidence_ids": [evidence], "rationale": "Reason."},
        }

    plan = {"per_arm_maximums": {"gepa": {"reflections": 2}}, "researcher_byte_budget": ARTIFACT_BYTES,
            "tasks": {"dev": task}, "reflection_approval": None}
    service = SharedResearchEpisodes("gepa", journal, plan, {}, worker, worker)
    records = [{"panel": "dev", "proposal_summaries": [{"evidence_id": evidence}]}]
    for attempt, reflective in enumerate((False, True), 1):
        result = service.revise(m1.BASELINE_AGENT, records, attempt=attempt, reflective=reflective)
        assert result["valid"] and len(m1.canonical_json_bytes(result["candidate_agent"])) > 4096
    assert caps == [ARTIFACT_BYTES, ARTIFACT_BYTES]


def test_recovered_candidates_need_both_development_and_selection_gates():
    train, selection = (SimpleNamespace(name="dev"),), (SimpleNamespace(name="val"),)
    usage = {"input_tokens": 100, "output_tokens": 100, "cached_input_tokens": 0}
    baseline = {"discovery": {"proposal_counts": {"invalid": 0}}, "fitness": {"fitness": .5},
                "resources": {"model": {"known_tokens": usage}}}
    agents = [{**m1.BASELINE_AGENT, "instruction": instruction} for instruction in ("first", "second")]
    recovery = {"incumbent_episodes": {"dev": baseline, "val": baseline}, "candidates": [
        {"attempt": attempt, "agent": agent, "sha256": m1.agent_hash(agent)} for attempt, agent in enumerate(agents, 1)
    ]}
    scores = {("first", "dev"): .4, ("first", "val"): .8, ("second", "dev"): .6, ("second", "val"): .7}
    recorded = []

    def evaluate(agent, tasks):
        return [{"research_score": {"research_score": scores[agent["instruction"], task.name]}, "usage": usage,
                 "all_valid": True, "all_comparable": True} for task in tasks]

    service = SimpleNamespace(plan={"recovery": recovery}, evaluate=evaluate, record=lambda *event: recorded.append(event))
    agent, results = _recover_gepa(service, train, selection)
    assert agent == agents[1]
    assert [row["eligible"] for row in results["recovery"]["candidates"]] == [False, True]
    assert len(recorded) == 2


def test_sealed_audit_cannot_be_authorized_as_optimizer_or_independent_task():
    start, end = m1.PANEL_RANGES["audit"]
    for role in ("development", "selection", "independent"):
        with pytest.raises(ValueError):
            episodes.EpisodeSpec(start, end, "multi-step", role=role)


def test_budget_matches_separate_output_tokens_and_rejects_approval_mismatch():
    approval = {
        "provider": "openrouter", "model": "vendor/model", "model_snapshot": "vendor/model-20261201",
        "endpoint": "kt/mxfp4", "input_tokens_per_call": 10_000, "output_tokens_per_call": 1_000,
        "input_usd_per_million": "1", "output_usd_per_million": "2", "seconds_per_call": 90,
        "total_tokens": 61_000, "total_usd": "0.072", "total_worker_seconds": 450,
    }
    prop, reflect, total = _budget(approval, 4_000, 3, 2)
    assert prop["output_tokens_per_call"] == 1000 and reflect["output_tokens_per_call"] == 4000
    assert total == {"input_tokens": 50_000, "output_tokens": 11_000, "total_tokens": 61_000,
                     "cost_usd": "0.072", "worker_seconds": 450}
    with pytest.raises(m1.CampaignBlocked, match="aggregate"):
        _budget({**approval, "total_tokens": 60_999}, 4_000, 3, 2)
    body = {"proposal_approval": approval}
    with pytest.raises(m1.CampaignBlocked, match="exact plan"):
        run_comparison({**body, "plan_sha256": m1.content_hash(body)}, {}, approved_sha256="wrong")


def test_independent_acceptance_requires_distinct_artifact_and_measured_gain():
    arms = {}
    for arm, gain in (("a0", 0), ("m1", .003), ("gepa", .006)):
        arms[arm] = {
            "researcher_sha256": arm, "resources": {"metered_cost_usd": "1"},
            "episodes": {
                f"{task}:{draw}": {"task": task, "draw": draw, "discovery": {"best_eligible_m1_gain": gain}}
                for task in range(4) for draw in range(2)
            },
        }
    assert _independent_result(arms, paid=True)["acceptance_criteria_met"]
    assert not _independent_result(arms, paid=False)["acceptance_criteria_met"]
    arms["gepa"]["researcher_sha256"] = "m1"
    assert not _independent_result(arms, paid=True)["acceptance_criteria_met"]
    del arms["a0"]["episodes"]["0:0"]
    assert _independent_result(arms, paid=True)["reason"] == "incomplete independent comparisons"


def test_gepa_native_two_generation_campaign_and_frozen_replay(tmp_path):
    pytest.importorskip("gepa")
    report = demonstrate(tmp_path)
    assert report["status"] == "complete"
    a0, m1_arm, gepa = (report["arms"][arm] for arm in ("a0", "m1", "gepa"))
    assert a0["researcher"] == m1.BASELINE_AGENT
    assert gepa["gepa"]["parents"] == [[None], [0], [1]]
    assert gepa["gepa"]["best_index"] == 2
    hashes = gepa["gepa"]["candidate_agent_sha256"]
    assert len(set(hashes)) == 3
    assert gepa["researcher_sha256"] == hashes[2] and gepa["researcher"]["parent_agent_hash"] == hashes[1]
    assert gepa["gepa"]["validation_fitness"] == sorted(gepa["gepa"]["validation_fitness"])
    dev = [row for row in gepa["episodes"].values() if row["task"] == "fixture-dev"]
    assert [row["fitness"]["best_eligible_m1_gain"] for row in dev[:2]] == [0, 0]
    assert dev[1]["fitness"]["fitness"] > dev[0]["fitness"]["fitness"]
    assert gepa["resources"]["proposal_dispatches"] == 18
    assert gepa["resources"]["reflection_dispatches"] == 2
    assert gepa["resources"]["executed_scenario_backtests"] == 48
    assert all(arm["resources"]["provider_dispatch_intents"] == 0 for arm in (a0, m1_arm, gepa))
    reflection = m1.CampaignJournal(tmp_path / "comparison" / "gepa" / "optimizer").read("dispatch_intent")
    for event in reflection:
        request = event["payload"]["request"]
        assert all(key.startswith("fixture-dev:") for key in request["evidence_ids"])
        assert "reference_sha256" not in m1.canonical_json_bytes(request).decode()
        assert "fitness" not in m1.canonical_json_bytes(request).decode()
    frozen = load_frozen_search(tmp_path / "comparison")
    assert frozen["researchers"]["gepa"] == gepa["researcher"]
    plan = report["plan"]
    references = {name: json.loads(Path(task["reference"]).read_bytes()) for name, task in plan["tasks"].items()}
    (tmp_path / "comparison" / "report.json").unlink()

    def forbidden(*args, **kwargs):
        pytest.fail("a settled campaign should be restored without a dispatch")

    assert m1.content_hash(run_comparison(plan, references, worker=forbidden)) == m1.content_hash(report)
    assert (tmp_path / "comparison" / "report.json").is_file()
