import json
from copy import deepcopy
from pathlib import Path

import pytest

import core.price_volume_agents as m1
import core.price_volume_episodes as episodes
from core.price_volume_evaluation import EPISODE_DISCOVERY, M1_PAIRED
from core.price_volume_fitness import VERSION, qualify, score_episode
from core.price_volume_optimization import _budget, _independent_result, load_frozen_search, run_comparison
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
    agent = {**m1.BASELINE_AGENT, "instruction": "Test the source of the prior metric before explaining an edit."}
    artifact = episodes.ResearcherArtifact.from_agent(agent)
    agent["instruction"] = "A later mutation"
    assert artifact.agent["instruction"] != agent["instruction"]
    calls = []

    def worker(researcher, request, **kwargs):
        assert m1.agent_hash(researcher) == artifact.sha256
        calls.append(request["proposal_index"])
        response = scripted_worker(researcher, request, **kwargs)
        if request["proposal_index"] == 2:
            reply = response["response"]
            reply["parent_policy_hash"] = reply["grounding"]["predicted_parent_policy_hash"] = episodes.P0_HASH
            reply["grounding"]["prior_metric_source_evidence_id"] = "p0:base"
        return response

    output = tmp_path / "episode"
    kwargs = {"data_root": prefix, "spec": episodes.EpisodeSpec(START, END, "multi-step", 3),
              "worker": worker, "researcher_id": "attribution-fixture", "researcher": artifact}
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
