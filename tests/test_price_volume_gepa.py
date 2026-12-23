"""Offline tests for the pinned GEPA engine and the existing M1 boundaries."""

import json
from types import SimpleNamespace

import httpx
import pytest

import core.price_volume_agents as m1
from core.price_volume_gepa import GepaResearchAdapter, comparison_plan, run_comparison
from core.price_volume_model import load_model_approval
from core.price_volume_research import prepare_research_prefix
from scripts.gepa_research import synthetic_worker
from scripts.m1_offline_demo import write_fixture

pytest.importorskip("gepa")


def _prefixes(root, *, historical=False):
    source, development, selection = (root / name for name in ("source", "development", "selection"))
    write_fixture(source)
    if historical:
        # Exercise the paid entry point against local fixtures through mock HTTP only.
        (source / "prices_provenance.json").write_text('{"alpaca_adjustment":"SPLIT"}', encoding="utf-8")
    prepare_research_prefix(source, development, end=m1.PANEL_RANGES["development"][1])
    prepare_research_prefix(source, selection, end=m1.PANEL_RANGES["selection"][1])
    return source, development, selection


def test_gepa_replays_m1_scores_and_links_diagnostics(tmp_path):
    _, development, selection = _prefixes(tmp_path)
    before = m1._campaign_source_hashes()
    reports = []
    for name in ("first", "replay"):
        output = tmp_path / name
        report = run_comparison(output, development, selection, worker=synthetic_worker)
        assert report["status"] == "complete"
        assert report["plan"]["synthetic"]
        arms = report["arms"]
        assert arms["gepa"]["gepa"]["metric_calls"] == 4
        assert arms["gepa"]["gepa"]["parents"] == [[None], [0]]
        assert arms["gepa"]["gepa"]["best_index"] == 1
        assert arms["gepa"]["selection"] == arms["m1"]["selection"]
        assert arms["gepa"]["selection"]["score_gain"] > 0
        assert [(arms[arm]["proposal_dispatches"], arms[arm]["reflection_dispatches"])
                for arm in ("a0", "m1", "gepa")] == [(8, 0), (8, 1), (8, 1)]
        journal = m1.CampaignJournal(output / "gepa")
        receipts = {event["payload"]["event_id"]: event["payload"]["result"]
                    for event in journal.read("policy_evaluated")}
        intent, = journal.find("dispatch_intent", "call_id", f"self_revision:g1:{m1.agent_hash(m1.BASELINE_AGENT)}")
        request = intent["payload"]["request"]
        assert len(request["development_receipts"]) == 2
        assert all(key.startswith("development:") for key in request["evidence_ids"])
        assert {"2023-01-03", "2024-12-31", "2025-12-31"}.isdisjoint(
            m1.canonical_json_bytes(request).decode().split('"'),
        )
        for proposal in request["development_receipts"]:
            for packet in proposal["diagnostics"].values():
                assert packet["receipt_sha256"] == m1.content_hash(receipts[packet["receipt_id"]])
        for arm in arms.values():
            del arm["wall_seconds"]
        reports.append(report)
    assert reports[0] == reports[1]
    assert before == m1._campaign_source_hashes()


def test_audit_and_unregistered_candidates_are_blocked(tmp_path):
    source, development, _ = _prefixes(tmp_path)
    output = tmp_path / "comparison"
    with pytest.raises(m1.CampaignBlocked, match="selection requires a prepared prefix"):
        run_comparison(output, development, source, worker=synthetic_worker)
    assert not output.exists()
    adapter = GepaResearchAdapter(None)
    with pytest.raises(m1.CampaignBlocked, match="only for the development"):
        adapter.evaluate(["audit"], adapter.seed_candidate)
    with pytest.raises(m1.CampaignBlocked, match="only for the development"):
        adapter.evaluate(["selection"], adapter.seed_candidate, capture_traces=True)
    with pytest.raises(m1.CampaignBlocked, match="validated researcher revision"):
        adapter.evaluate(["development"], {**adapter.seed_candidate, "strategy": "unapproved"})


def test_gepa_fitness_preserves_incomplete_scores_and_filters_validation_traces():
    record = {
        "event_id": "episode-1", "all_valid": True, "all_comparable": False,
        "research_score": {"research_score": None},
    }
    adapter = GepaResearchAdapter(SimpleNamespace(run=lambda panel, agent: record))
    train, selection = adapter.batch_evaluate([
        (adapter.seed_candidate, ["development"]), (adapter.seed_candidate, ["selection"]),
    ])
    assert train.scores == selection.scores == [-1.0]
    assert train.trajectories == [record]
    assert train.trajectories[0]["research_score"]["research_score"] is None
    assert selection.trajectories is None
    assert selection.outputs == ["episode-1"]


def test_invalid_proposal_and_revision_are_retained_without_extra_dispatch(tmp_path):
    _, development, selection = _prefixes(tmp_path)

    def invalid_worker(agent, request, **kwargs):
        result = synthetic_worker(agent, request, **kwargs)
        if request["phase"] == "self_revision":
            result["response"]["evidence_ids"] = ["audit:unavailable"]
        elif request["proposal_index"] == 1:
            result["response"]["evidence_ids"] = ["audit:unavailable"]
            result["response"]["prediction"]["rationale"] = "UNVALIDATED"
        return result

    report = run_comparison(tmp_path / "comparison", development, selection, worker=invalid_worker)
    arm = report["arms"]["gepa"]
    assert arm["gepa"]["metric_calls"] == 2
    assert arm["gepa"]["validation_fitness"] == [-1.0]
    assert arm["reflection_dispatches"] == 1
    assert arm["proposal_dispatches"] == 4
    for episode in arm["episodes"]:
        invalid, valid = episode["proposal_summaries"]
        assert not invalid["valid"] and invalid["utility"]["utility"] == 0
        assert invalid["prediction"] is None and valid["valid"]


def test_uncertain_reflection_is_never_retried(tmp_path):
    _, development, selection = _prefixes(tmp_path)
    output = tmp_path / "comparison"
    calls = []

    def unknown_worker(agent, request, **kwargs):
        calls.append(request["phase"])
        if request["phase"] == "self_revision":
            return {"status": "timeout", "usage": None}
        return synthetic_worker(agent, request, **kwargs)

    with pytest.raises(m1.CampaignBlocked, match="usage is unknown"):
        run_comparison(output, development, selection, seed=173, worker=unknown_worker)
    with pytest.raises(FileExistsError):
        run_comparison(output, development, selection, seed=173, worker=unknown_worker)
    assert calls == ["sequential_research"] * 4 + ["self_revision"]
    report = json.loads((output / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "incomplete"
    assert report["arms"]["gepa"]["unknown_usage_dispatches"] == 1


def test_openrouter_caps_and_routes_both_request_types(tmp_path, monkeypatch):
    _, development, selection = _prefixes(tmp_path, historical=True)
    approval_file = tmp_path / "approval.json"
    approval_file.write_text(json.dumps({
        "model": "openai/test-model", "provider": "openrouter", "endpoint": "test/provider",
        "model_snapshot": "openai/test-model-20250101",
        "input_tokens_per_call": 32_768, "output_tokens_per_call": 1_024,
        "total_tokens": 26 * (32_768 + 1_024), "seconds_per_call": 10, "total_worker_seconds": 260,
        "input_usd_per_million": "1", "output_usd_per_million": "1", "total_usd": "1",
    }), encoding="utf-8")
    approval = load_model_approval(approval_file)
    options = {"seed": 172, "feedback": "enriched"}
    with pytest.raises(m1.CampaignBlocked, match="budget cannot reserve"):
        comparison_plan(development, selection, approval={**approval, "total_worker_seconds": 259}, **options)
    plan, _ = comparison_plan(development, selection, approval=approval, **options)
    output = tmp_path / "comparison"
    with pytest.raises(m1.CampaignBlocked, match="approved plan digest"):
        run_comparison(output, development, selection, approval=approval, approved_plan_sha256="wrong")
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
        content = synthetic_worker(**packet, runtime=None, worker_dir=None)["response"]
        messages.append(packet["request"]["phase"])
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
    report = run_comparison(output, development, selection, approval=approval, approved_plan_sha256=m1.content_hash(plan))
    assert len(messages) == 26 and messages.count("self_revision") == 2
    assert report["arms"]["gepa"]["metered_cost_usd"] == "0.0045"
    assert report["arms"]["gepa"]["unknown_cost_dispatches"] == 0
