from __future__ import annotations

import json
from math import sqrt
from statistics import stdev

import pytest

import core.price_volume_agents as m1
import core.price_volume_feedback as study
from core.price_volume_diagnostics import diagnostic_delta, project_receipt
from core.price_volume_feedback_report import RUBRIC, feedback_report
from core.price_volume_research import INITIAL_EQUITY_USD, PolicySpec, evaluate_policy, prepare_research_prefix


def test_diagnostics_link_receipts_and_use_causal_signal_features(price_volume_market_factory):
    market = price_volume_market_factory(
        close_overrides={("AAA", 202): 22.0, ("AAA", 205): 18.0},
        volume_overrides={("AAA", 202): 2_000.0},
    )
    days = market["sessions"]
    result = evaluate_policy(market, PolicySpec(), start=days[201], end=days[210])
    assert result["status"] == "complete"
    assert result["metrics"]["closed_trade_count"] == 1
    packet = project_receipt(result, receipt_id="test:base", data=market)
    assert packet["receipt_sha256"] == m1.content_hash(result)
    assert packet == project_receipt(result, receipt_id="test:base", data=market)
    assert packet["summary"]["profit_factor"] == 0
    assert packet["summary"]["expectancy_usd"] == result["metrics"]["closed_trades"][0]["pnl"]
    assert packet["summary"]["mean_holding_sessions"] == 3
    assert packet["details"]["exit_counts"] == {"prior_low_break": 1}
    assert packet["summary"]["turnover"] == pytest.approx(result["metrics"]["turnover"])
    equity = [INITIAL_EQUITY_USD, *(row["equity"] for row in result["daily_equity"])]
    returns = [current / previous - 1 for previous, current in zip(equity[:-1], equity[1:], strict=True)]
    assert packet["summary"]["sharpe"] == pytest.approx(sqrt(252) * sum(returns) / len(returns) / stdev(returns))
    assert packet["summary"]["sortino"] == pytest.approx(
        sqrt(252) * sum(returns) / len(returns) / sqrt(sum(min(value, 0) ** 2 for value in returns) / len(returns))
    )
    features = packet["details"]["signal_features"]
    assert features["matched"] == features["executed_entries"] == 1
    assert features["features"]["volume_ratio"]["buckets"][-1]["closed_trades"] == 1

    # The same completed receipt viewed after changing observations strictly
    # after the signal cannot change the reconstructed entry features.
    market["bars"].loc[market["bars"]["date"] >= days[203], ["close", "volume"]] = 10_000.0
    assert project_receipt(result, receipt_id="test:base", data=market)["details"]["signal_features"] == features
    with pytest.raises(ValueError, match="input hashes"):
        project_receipt(result, receipt_id="test:base", data={**market, "input_hashes": {"different": "source"}})


def test_zero_and_partial_receipts_keep_undefined_distinct(price_volume_market_factory):
    market = price_volume_market_factory(missing_bars={("SPY", 210)})
    # Preserve the planned market calendar so the missing SPY bar surfaces as
    # an incomplete observation instead of disappearing as a non-session.
    days = market["sessions"]
    full = evaluate_policy(market, PolicySpec(), start=days[200], end=days[207])
    packet = project_receipt(full, receipt_id="complete:base", data=market)
    assert packet["summary"]["closed_trades"] == packet["summary"]["turnover"] == 0
    assert packet["summary"]["sharpe"] is None
    assert packet["summary"]["sortino"] is None
    assert packet["undefined"]["profit_factor"] == "no_realized_losses"

    partial = evaluate_policy(market, PolicySpec(), start=days[200], end=days[214])
    assert partial["status"] == "incomplete"
    observed = project_receipt(partial, receipt_id="partial:base", data=market)
    assert observed["coverage"]["missing_sessions"] > 0
    assert observed["summary"]["closed_trades"] is None
    assert observed["details"]["trade_pnl_usd"] is None
    assert observed["undefined"]["sharpe"] == "partial_receipt"
    assert set(diagnostic_delta(observed, observed)["candidate_minus_reference"].values()) == {None}
    with pytest.raises(ValueError, match="same panel"):
        diagnostic_delta(packet, observed)


@pytest.fixture
def development_bundle(synthetic_research_bundle, tmp_path):
    development = tmp_path / "development"
    prepare_research_prefix(synthetic_research_bundle, development, end=study.PANEL[1])
    return development


def _worker(agent, request, *, runtime, worker_dir):
    assert agent == m1.BASELINE_AGENT
    slot = request["proposal_index"]
    prior = request["sequential_feedback"]
    return {
        "status": "complete",
        "response": {
            "parent_policy_hash": request["allowed_parent_policy_hashes"][0],
            "context_sha256": request["context_sha256"],
            "changes": {"volume_multiplier": {1: 1.75, 2: 2.0, 3: 1.25, 4: 1.75}[slot]},
            "evidence_ids": [prior["evidence_id"]] if prior else request["evidence_ids"][:1],
            "prediction": {
                "rationale": "A change in eligible signals could increase closed trades. "
                             "An unchanged trade count would contradict that mechanism.",
                "metric": "closed_trades",
                "direction": "increase",
                "minimum_effect": 1,
                "prior_verdict": prior["hypothesis_outcome"]["verdict"] if prior else None,
            },
        },
        "usage": {"input_tokens": 1000, "output_tokens": 100, "cached_input_tokens": 0},
    }


def test_paired_study_isolates_treatment_tracks_duplicates_and_resumes(development_bundle, tmp_path, monkeypatch):
    monkeypatch.setattr(study, "PAIRS", 1)
    output = tmp_path / "comparison"
    m1_before = m1._campaign_source_hashes()
    study.run_feedback_study(output, data_root=development_bundle)
    control_only, _ = feedback_report(output)
    assert control_only["status"] == "control_only"
    assert control_only["model_dispatches"] == 0
    assert control_only["pairs"][0]["arms"]["search"]["candidate_scenario_evaluations"] == 8

    study.run_feedback_study(output, data_root=development_bundle, worker=_worker)
    left = m1.CampaignJournal(output / "pair-1" / "aggregate")
    right = m1.CampaignJournal(output / "pair-1" / "enriched")
    for aggregate, enriched in zip(left.read("dispatch_intent"), right.read("dispatch_intent"), strict=True):
        left_request = aggregate["payload"]["request"].copy()
        right_request = enriched["payload"]["request"].copy()
        assert len(m1.canonical_json_bytes({"agent": m1.BASELINE_AGENT, "request": right_request})) <= m1.MAX_REQUEST_BYTES
        diagnostics = right_request.pop("diagnostics")
        assert left_request.pop("context_sha256") != right_request.pop("context_sha256")
        assert left_request == right_request
        assert "2025" not in right_request["evidence_ids"]
        assert diagnostics["policy_diagnostics"][study.BASELINE_ID]["base"]["receipt_id"] == "p0:development:base"
        if right_request["proposal_index"] == 3:
            assert diagnostics["candidate_minus_parent"]["base"]["reference_receipt_id"] == "p0:development:base"
            assert diagnostics["candidate_minus_p0"]["base"]["candidate_receipt_id"] == "proposal:2:base"

    report, review = feedback_report(output)
    assert report["status"] == "complete"
    assert report["genuine_model_outputs"] is False
    assert report["model_dispatches"] == 8
    assert report["mean_paired_informative_yield_difference"] is None
    assert len(review["packets"]) == 6
    assert all(set(item) == {"evidence", "proposal"} for item in review["packets"].values())
    for arm in study.ARMS:
        summary = report["pairs"][0]["arms"][arm]
        assert summary["structurally_valid"] == 4
        assert summary["unique_evaluated"] == summary["comparable"] == 3
        assert summary["duplicates"] == 1
        assert summary["candidate_scenario_evaluations"] == 6

    reviews = {key: dict.fromkeys(RUBRIC, True) for key in review["packets"]}
    reviewed, _ = feedback_report(output, reviews=reviews)
    assert reviewed["pairs"][0]["arms"]["enriched"]["informative_yield"] == 0.75
    assert reviewed["mean_paired_informative_yield_difference"] == 0

    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("settled proposal was dispatched again")

    study.run_feedback_study(output, data_root=development_bundle, worker=unexpected_dispatch)
    assert feedback_report(output) == (report, review)
    assert m1._campaign_source_hashes() == m1_before


def test_study_rejects_full_input_and_blocks_further_dispatch_on_unknown_usage(
    synthetic_research_bundle, development_bundle, tmp_path, monkeypatch,
):
    monkeypatch.setattr(study, "PAIRS", 1)
    output = tmp_path / "comparison"
    with pytest.raises(m1.CampaignBlocked, match="development input"):
        study.run_feedback_study(output, data_root=synthetic_research_bundle)
    assert not output.exists()
    calls = []

    def unsettled(agent, request, *, runtime, worker_dir):
        calls.append(request)
        return {"status": "timeout", "usage": None}

    for _ in range(2):
        with pytest.raises(m1.CampaignBlocked, match="usage is unknown"):
            study.run_feedback_study(output, data_root=development_bundle, worker=unsettled)
    report, _ = feedback_report(output)
    assert report["status"] == "incomplete"
    assert report["model_dispatches"] == len(calls) == 1
    assert report["pairs"][0]["arms"]["aggregate"]["unknown_usage_dispatches"] == 1


def test_enriched_request_drops_optional_details_symmetrically(development_bundle, tmp_path, monkeypatch):
    monkeypatch.setattr(study, "PAIRS", 1)
    output = tmp_path / "comparison"
    data = study.load_existing_data(development_bundle)
    with m1.campaign_lock(output):
        journal = m1.CampaignJournal(output, create_identity={"test": "projection"})
        baseline = study._evaluate(journal, study.BASELINE_ID, PolicySpec(), data)
    fields = dict(arm="enriched", slot=1, data=data, baseline=baseline, previous=None, evaluations={})
    full, _ = study._request(**fields, byte_limit=m1.MAX_REQUEST_BYTES)
    limit = study._request_size(full) - 200
    compact, _ = study._request(**fields, byte_limit=limit)
    persisted_baseline = json.loads(m1.canonical_json_bytes(baseline))
    replayed, _ = study._request(**{**fields, "baseline": persisted_baseline}, byte_limit=limit)

    assert study._request_size(compact) <= limit
    assert m1.canonical_json_bytes(compact) == m1.canonical_json_bytes(replayed)
    assert compact["diagnostics"]["omitted_details"]
    assert set(compact["diagnostics"]["policy_diagnostics"][study.BASELINE_ID]["base"].get("details", {})) == set(
        compact["diagnostics"]["policy_diagnostics"][study.BASELINE_ID]["stress"].get("details", {})
    )
    assert compact["evidence_ids"] == full["evidence_ids"]
    assert compact["diagnostics"]["policy_diagnostics"][study.BASELINE_ID]["base"]["summary"] == (
        full["diagnostics"]["policy_diagnostics"][study.BASELINE_ID]["base"]["summary"]
    )
    with pytest.raises(m1.CampaignBlocked, match="request envelope"):
        study._request(**fields, byte_limit=500)


def test_study_approved_worker_meters_both_arms_and_sends_only_local_evidence(
    development_bundle, tmp_path, monkeypatch,
):
    import httpx

    monkeypatch.setattr(study, "PAIRS", 1)
    monkeypatch.setattr(study, "SLOTS", 2)
    monkeypatch.delenv("OPENROUTER", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-test-key")
    approval = {
        "provider": "openrouter", "model": "moonshotai/kimi-k3.1-pro", "endpoint": "wafer/us",
        "model_snapshot": "moonshotai/kimi-k3.1-pro-20261023",
        "input_tokens_per_call": 32_000, "output_tokens_per_call": 2_000, "total_tokens": 136_000,
        "input_usd_per_million": "1", "output_usd_per_million": "3", "total_usd": "0.152",
        "seconds_per_call": 15, "total_worker_seconds": 60,
    }
    requests = []

    def endpoint(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": {"id": approval["model"], "endpoints": [{
                "tag": approval["endpoint"], "name": f"Wafer | {approval['model_snapshot']}",
                "provider_name": "Wafer", "context_length": 32_000, "max_completion_tokens": 2_000,
                "supported_parameters": ["max_tokens", "response_format", "structured_outputs", "reasoning"],
                "pricing": {"prompt": "0.000001", "completion": "0.000003"},
            }]}})
        body = json.loads(request.content)
        data = json.loads(body["messages"][1]["content"])
        prompt = data["request"]
        enriched = "diagnostics" in prompt
        response = _worker(data["agent"], prompt, runtime={}, worker_dir=None)["response"]
        if prompt["proposal_index"] == 1:
            response["changes"] = {"exit_sessions": 5 if enriched else 20}
        requests.append(body)
        return httpx.Response(200, json={
            "id": f"mock-{len(requests)}", "provider": "Wafer", "model": approval["model_snapshot"],
            "usage": {"prompt_tokens": 1_000, "completion_tokens": 100, "cost": 0.0013},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(response)}}],
        })

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(endpoint), **kwargs))
    output = tmp_path / "comparison"
    with pytest.raises(m1.CampaignBlocked, match="cannot reserve"):
        study.run_feedback_study(
            output, data_root=development_bundle, worker=study.invoke_openrouter,
            model_runtime={"approval": {**approval, "total_usd": "0.151"}},
        )
    assert not output.exists() and not requests
    study.run_feedback_study(
        output, data_root=development_bundle, worker=study.invoke_openrouter, model_runtime={"approval": approval},
    )
    assert len(requests) == 4
    for body in requests:
        assert body["provider"]["only"] == ["wafer/us"]
        assert body["max_tokens"] == 2_000
        assert body["tools"] == []
        sent = json.loads(body["messages"][1]["content"])["request"]
        assert body["response_format"]["json_schema"]["schema"]["properties"]["context_sha256"]["enum"] == [
            sent["context_sha256"],
        ]
        if sent["proposal_index"] == 2:
            assert sent["sequential_feedback"]["policy"]["exit_sessions"] == (5 if "diagnostics" in sent else 20)
    report, _ = feedback_report(output)
    assert report["model_dispatches"] == 4
    for arm in study.ARMS:
        assert report["pairs"][0]["arms"][arm]["provider_cost_usd"] == "0.0026"
