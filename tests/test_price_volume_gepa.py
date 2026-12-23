"""Exercise GEPA's real evolutionary engine over the deterministic M1 evaluator."""

import json
from types import SimpleNamespace

import httpx
import pytest

import core.price_volume_agents as m1
import core.price_volume_gepa as study
from core.price_volume_gepa import (
    SEARCH_EPISODES,
    SELECTION,
    TRAIN,
    Episode,
    GepaResearchAdapter,
    SearchBudget,
    comparison_plan,
    prepare_comparison,
    run_comparison,
)
from core.price_volume_gepa_review import holdout_plan, hypothesis_review, run_holdout
from core.price_volume_model import load_model_approval
from core.price_volume_research import prepare_research_prefix
from scripts.gepa_research import synthetic_worker
from scripts.m1_offline_demo import write_fixture

pytest.importorskip("gepa")


def _prefixes(root, *, historical=False):
    source, prepared = root / "source", root / "prepared"
    write_fixture(source)
    if historical:
        # Exercise the paid entry point against local fixtures through mock HTTP only.
        (source / "prices_provenance.json").write_text('{"alpaca_adjustment":"SPLIT"}', encoding="utf-8")
    prepare_comparison(source, prepared)
    return source, prepared


def _without_timing(item):
    if isinstance(item, dict):
        return {key: _without_timing(value) for key, value in item.items() if not key.startswith("wall_seconds")}
    if isinstance(item, list):
        return [_without_timing(obj) for obj in item]
    return item


def test_gepa_replays_two_branched_generations_with_receipt_linked_feedback(tmp_path):
    source, prepared = _prefixes(tmp_path)
    before = m1._campaign_source_hashes()
    out = tmp_path / "first"
    report = run_comparison(out, prepared, worker=synthetic_worker)
    replay = run_comparison(tmp_path / "replay", prepared, worker=synthetic_worker)
    assert _without_timing(report) == _without_timing(replay)
    assert before == m1._campaign_source_hashes()

    assert report["status"] == "complete" and report["plan"]["synthetic"]
    assert report["plan"]["max_dispatches"] == {"a0": 40, "m1": 44, "gepa": 44}
    arms = report["arms"]
    gepa = arms["gepa"]["gepa"]
    assert gepa["metric_calls"] == 24
    assert gepa["parents"] == [[None], [0], [0], [2], [1]]
    assert gepa["generations"][0]["best_selection_fitness"] < gepa["generations"][1]["best_selection_fitness"]
    assert gepa["pareto_front"]["selection-h1"] != gepa["pareto_front"]["selection-h2"]
    assert arms["a0"]["reflection_dispatches"] == 0
    assert arms["gepa"]["proposal_dispatches"] == 40 and arms["gepa"]["reflection_dispatches"] == 4
    assert arms["gepa"]["cached_episodes"] > 0
    assert arms["gepa"]["repeated_policies_on_episode"] > 0
    assert arms["gepa"]["selection"]["decision"] == "accepted"
    assert any(mutation["duplicate_of"] for mutation in arms["m1"]["mutations"])

    journal = m1.CampaignJournal(out / "gepa")
    receipts = {event["payload"]["event_id"]: event["payload"]["result"]
                for event in journal.read("policy_evaluated")}
    revisions = [event["payload"]["request"] for event in journal.read("dispatch_intent")
                 if event["payload"]["request"]["phase"] == "self_revision"]
    for request in revisions:
        assert "reusable" in request["revision_task"]
        assert len(request["development_receipts"]) == 4
        assert all(key.startswith("development-") for key in request["evidence_ids"])
        assert all("selection-" not in key for key in request["evidence_ids"])
        for proposal in request["development_receipts"]:
            for packet in proposal["diagnostics"].values():
                assert packet["receipt_sha256"] == m1.content_hash(receipts[packet["receipt_id"]])
    assert {record["end"] for record in receipts.values()} <= {episode.end for episode in SEARCH_EPISODES}

    reviews = hypothesis_review(out)
    assert all(set(packet) == {"evidence", "proposal"} for packet in reviews["packets"].values())
    scored = hypothesis_review(out, {key: dict.fromkeys(reviews["rubric"], True) for key in reviews["packets"]})
    assert scored["arms"]["gepa"]["informative_per_offer"] == 1
    assert scored["arms"]["gepa"]["useful_refutations"] == arms["gepa"]["refuted_predictions"]

    unseen = Episode("holdout-1", "2023-01-03", "2023-12-29")
    prefix = tmp_path / "unseen"
    prepare_research_prefix(source, prefix, end=unseen.end)
    independent = run_holdout(tmp_path / "independent", out, [(unseen, prefix)], worker=synthetic_worker)
    assert independent["status"] == "complete"
    for arm, measured in independent["arms"].items():
        assert measured["reflection_dispatches"] == 0
        assert measured["proposal_dispatches"] == 2
        assert measured["frozen_agent_sha256"] == arms[arm]["frozen_agent_sha256"]
    assert independent["arms"]["gepa"]["independent_evaluation"]["research_score"]["research_score"] > 0
    with pytest.raises(m1.CampaignBlocked, match="after the search cutoff"):
        holdout_plan(out, [(SELECTION[-1], prepared / SELECTION[-1].name)], approval=None)


def test_audit_and_unregistered_candidates_are_blocked(tmp_path):
    source, prepared = _prefixes(tmp_path)
    root = tmp_path / "bad"
    root.mkdir()
    for task in SEARCH_EPISODES[:-1]:
        (root / task.name).symlink_to(prepared / task.name, target_is_directory=True)
    (root / SELECTION[-1].name).symlink_to(source, target_is_directory=True)
    output = tmp_path / "comparison"
    with pytest.raises(m1.CampaignBlocked, match="selection-h2 requires a prepared prefix ending 2022"):
        run_comparison(output, root, worker=synthetic_worker)
    assert not output.exists()
    adapter = GepaResearchAdapter(None)
    with pytest.raises(m1.CampaignBlocked, match="only for registered development"):
        adapter.evaluate(["audit"], adapter.seed_candidate)
    with pytest.raises(m1.CampaignBlocked, match="only for registered development"):
        adapter.evaluate([SELECTION[0].name], adapter.seed_candidate, capture_traces=True)
    with pytest.raises(m1.CampaignBlocked, match="validated researcher revision"):
        adapter.evaluate([TRAIN[0].name], {**adapter.seed_candidate, "strategy": "unapproved"})


def test_gepa_fitness_preserves_incomplete_scores_and_filters_validation_traces():
    record = {
        "event_id": "episode-1", "all_valid": True, "all_comparable": False,
        "research_score": {"research_score": None},
    }
    adapter = GepaResearchAdapter(SimpleNamespace(run=lambda panel, agent: record))
    train, selection = adapter.batch_evaluate([
        (adapter.seed_candidate, [TRAIN[0].name]), (adapter.seed_candidate, [SELECTION[0].name]),
    ])
    assert train.scores == selection.scores == [-1.0]
    assert train.trajectories[0]["research_score"]["research_score"] is None
    assert selection.trajectories is None and selection.outputs == ["episode-1"]


def test_invalid_proposals_and_revisions_are_journaled_and_consume_budget(tmp_path):
    _, prepared = _prefixes(tmp_path)

    def invalid_worker(agent, request, **kwargs):
        result = synthetic_worker(agent, request, **kwargs)
        if request["phase"] == "self_revision":
            result["response"]["evidence_ids"] = ["audit:unavailable"]
        elif request["proposal_index"] == 1:
            result["response"]["evidence_ids"] = ["audit:unavailable"]
            result["response"]["prediction"]["rationale"] = "UNVALIDATED"
        return result

    report = run_comparison(tmp_path / "comparison", prepared, worker=invalid_worker, budget=SearchBudget(2, 1))
    arm = report["arms"]["gepa"]
    assert arm["gepa"]["validation_fitness"] == [-1.0]
    assert [item["candidate_count"] for item in arm["gepa"]["generations"]] == [1, 1]
    assert arm["reflection_dispatches"] == 2 and arm["proposal_dispatches"] == 8
    assert all(mutation["candidate_agent_hash"] is None for mutation in arm["mutations"])
    for episode in arm["episodes"]:
        invalid, valid = episode["proposal_summaries"]
        assert not invalid["valid"] and invalid["utility"]["utility"] == 0
        assert invalid["prediction"] is None and valid["valid"]


def test_uncertain_reflection_stops_later_batch_work_and_never_retries(tmp_path):
    _, prepared = _prefixes(tmp_path)
    output = tmp_path / "comparison"
    calls = []

    def unknown_worker(agent, request, **kwargs):
        calls.append(request["phase"])
        if request["phase"] == "self_revision" and request["generation"] == 2:
            return {"status": "timeout", "usage": None}
        return synthetic_worker(agent, request, **kwargs)

    with pytest.raises(m1.CampaignBlocked, match="usage is unknown"):
        run_comparison(output, prepared, seed=173, worker=unknown_worker)
    with pytest.raises(FileExistsError):
        run_comparison(output, prepared, seed=173, worker=unknown_worker)
    assert calls == ["sequential_research"] * 8 + ["self_revision"] * 2
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "incomplete"
    assert list(report["arms"]) == ["gepa"]
    assert report["arms"]["gepa"]["unknown_usage_dispatches"] == 1


def test_openrouter_comparison_enforces_explicit_global_reservation_and_routes_both_request_types(tmp_path, monkeypatch):
    _, prepared = _prefixes(tmp_path, historical=True)
    budget = SearchBudget(2, 1)
    max_calls = sum(budget.dispatch_limits().values())
    assert max_calls == 76
    reserved_calls = max_calls + 5
    approval_file = tmp_path / "approval.json"
    approval_file.write_text(json.dumps({
        "model": "openai/test-model", "provider": "openrouter", "endpoint": "test/provider",
        "model_snapshot": "openai/test-model-20250101",
        "input_tokens_per_call": 32_768, "output_tokens_per_call": 1_024,
        "total_tokens": reserved_calls * (32_768 + 1_024), "seconds_per_call": 10,
        "total_worker_seconds": reserved_calls * 10, "prior_dispatch_intents": 5,
        "input_usd_per_million": "1", "output_usd_per_million": "1", "total_usd": "3",
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="27 approved intents"):
        load_model_approval(approval_file)
    approval = load_model_approval(approval_file, comparison=True)
    options = {"seed": 172, "feedback": "enriched", "budget": budget, "reflection": "m1"}
    with pytest.raises(m1.CampaignBlocked, match="budget cannot reserve"):
        comparison_plan(prepared, approval={**approval, "total_worker_seconds": reserved_calls * 10 - 1}, **options)
    plan, _ = comparison_plan(prepared, approval=approval, **options)
    output = tmp_path / "comparison"
    with pytest.raises(m1.CampaignBlocked, match="approved plan digest"):
        run_comparison(output, prepared, approval=approval, approved_plan_sha256="wrong", **options)
    assert not output.exists()

    messages = []
    route = {
        "tag": approval["endpoint"], "name": f"Mock | {approval['model_snapshot']}", "provider_name": "Mock",
        "context_length": approval["input_tokens_per_call"], "max_completion_tokens": 1024,
        "pricing": {"prompt": "0.000001", "completion": "0.000001"},
        "supported_parameters": ["reasoning", "max_tokens", "response_format", "structured_outputs"],
    }

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": {"id": approval["model"], "endpoints": [route]}})
        body = json.loads(request.content)
        assert body["provider"]["only"] == [approval["endpoint"]]
        assert body["provider"]["allow_fallbacks"] is False
        assert body["tools"] == body["plugins"] == []
        packet = json.loads(body["messages"][1]["content"])
        if packet["request"]["phase"] != "self_revision":
            assert "under 1,000 characters" in packet["request"]["evidence_guidance"]
        content = synthetic_worker(**packet, runtime=None, worker_dir=None)["response"]
        messages.append(packet["request"])
        return httpx.Response(200, json={
            "id": "test", "model": approval["model_snapshot"], "provider": "Mock",
            "usage": {"prompt_tokens": 400, "completion_tokens": 100, "cost": 0.0005},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}],
        })

    async_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: async_client(
        **kwargs, transport=httpx.MockTransport(handler),
    ))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER", "offline-mock")
    report = run_comparison(
        output, prepared, approval=approval, approved_plan_sha256=m1.content_hash(plan), **options,
    )
    assert len(messages) == max_calls
    revisions = [request for request in messages if request["phase"] == "self_revision"]
    assert len(revisions) == 4 and len({request["revision_task"] for request in revisions}) == 1
    assert report["arms"]["gepa"]["metered_cost_usd"] == "0.0130"
    assert report["arms"]["gepa"]["unknown_cost_dispatches"] == 0


def test_dispatch_pacer_spaces_calls_by_start_time(monkeypatch):
    now = 100
    pauses = []

    def advance(seconds):
        nonlocal now
        now += seconds
        pauses.append(seconds)

    monkeypatch.setattr(study, "monotonic", lambda: now)
    monkeypatch.setattr(study, "sleep", advance)
    before_dispatch = study._dispatch_pacer(22)
    before_dispatch()
    now += 8
    before_dispatch()
    now += 30
    before_dispatch()
    assert pauses == [14]
