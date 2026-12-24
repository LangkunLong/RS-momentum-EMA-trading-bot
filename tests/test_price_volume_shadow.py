from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import core.price_volume_agents as m1
import core.price_volume_shadow as shadow
from core.price_volume_model import _openrouter_schema
from core.price_volume_shadow import (
    prepare_trial,
    propose_trial,
    record_observation,
    register_trial,
    settle_trial,
    shadow_report,
    shadow_request,
)
from core.shadow_alpaca_data import SOURCE, observation


def _session(day):
    return {"date": day, "open": f"{day}T14:30:00+00:00", "close": f"{day}T21:00:00+00:00"}


def _at(day, hour=23):
    return datetime.fromisoformat(day).replace(hour=hour, tzinfo=timezone.utc)


def _observation(data, day, source="fixture"):
    frame = data["bars"].loc[data["bars"]["date"] == day, ["ticker", "open", "high", "low", "close", "volume"]]
    return {"date": day, "source": source, "bars": frame.to_dict("records")}


def _inputs(data, start, end):
    sessions = data["sessions"]
    warmup = {
        "source": "fixture",
        "captured_at": _at(sessions[start - 1]).isoformat(),
        "observations": [
            {"date": day, "bars": _observation(data, day)["bars"]} for day in sessions[:start]
        ],
    }
    plan = {
        "sessions": [_session(day) for day in sessions[start:end]],
        "change": {"volume_multiplier": 2.0},
        "search_seed": 174,
        "evidence_ids": ["warmup"],
        "prediction": {
            "rationale": "Test if extra volume confirmation reduces drawdown in both cost scenarios.",
            "metric": "max_drawdown",
            "direction": "decrease",
            "minimum_effect": 0.01,
            "prior_verdict": None,
        },
    }
    return warmup, plan


def _response(request, plan):
    return {
        "status": "complete",
        "usage": {"input_tokens": 1000, "output_tokens": 100, "cached_input_tokens": 0},
        "response": {
            "parent_policy_hash": request["allowed_parent_policy_hashes"][0],
            "context_sha256": request["context_sha256"],
            "changes": plan["change"],
            "prediction": plan["prediction"],
            "evidence_ids": plan["evidence_ids"],
        },
    }


def test_shadow_evaluates_frozen_trial_and_requires_measured_followup(tmp_path, price_volume_market_factory):
    data = price_volume_market_factory(
        tickers=("AAA",), close_overrides={("AAA", 203): 23.0, ("AAA", 207): 16.0},
        volume_overrides={("AAA", 203): 3200.0},
    )
    warmup, plan = _inputs(data, 204, 224)
    days = data["sessions"][204:224]
    output = tmp_path / "first"
    preopen = _at(data["sessions"][203])
    prepared = prepare_trial(output, plan=plan, warmup=warmup, now=preopen)
    assert prepared["status"] == "awaiting_proposal"
    assert prepared["next_session"] is None
    with pytest.raises(ValueError, match="before recording observations"):
        record_observation(output, observation=_observation(data, days[0]), now=_at(days[0]))
    with pytest.raises(ValueError, match="before settlement"):
        settle_trial(output)

    first_call = []

    def first_worker(agent, request, *, runtime, worker_dir):
        assert agent == m1.BASELINE_AGENT
        assert request == shadow_request(output)
        assert request["evaluation_packet"]["warmup_through"] < request["panel_start"]
        assert request["sequential_feedback"] is None
        first_call.append(request["context_sha256"])
        return _response(request, plan)

    registered = propose_trial(output, worker=first_worker, now=preopen)
    assert propose_trial(output, worker=first_worker, now=preopen) == registered
    assert first_call == [prepared["researcher_context_sha256"]]
    assert registered["status"] == "awaiting_observations"
    assert registered["candidate"]["volume_multiplier"] == 2.0
    assert registered["search"] != registered["candidate"]
    with pytest.raises(ValueError, match="full forward window"):
        settle_trial(output)

    for day in days:
        report = record_observation(output, observation=_observation(data, day), now=_at(day))
    assert report["status"] == "ready_to_settle"
    assert report["observations"][0]["seconds_after_close"] == 7200

    result = settle_trial(output)
    feedback = result["feedback"]
    assert result["status"] == "settled"
    assert feedback["hypothesis_outcome"] == {"verdict": "rejected", "signed_effects": {"base": 0, "stress": 0}}
    assert feedback["scores"]["candidate"]["comparable"]
    assert set(feedback["scores"]) == {"candidate", "search"}
    assert settle_trial(output) == result == shadow_report(output)
    events = m1.CampaignJournal(output)
    assert len(events.read("policy_evaluated")) == 6
    for event in events.read("policy_evaluated"):
        eid = event["payload"]["event_id"]
        arm, scenario = eid.split(":")
        assert feedback["receipts"][arm][scenario] == m1.content_hash(event["payload"]["result"])

    warmup_next, next_plan = _inputs(data, 224, 244)
    next_plan["evidence_ids"].append(feedback["evidence_id"])
    next_plan["prediction"]["prior_verdict"] = "supported"
    next_plan["change"] = {"breakout_sessions": 30}
    with pytest.raises(m1.InvalidWorkerOutput, match="acknowledge"):
        register_trial(tmp_path / "next", plan=next_plan, warmup=warmup_next, previous=output, now=_at(days[-1]))
    next_plan["prediction"].update(
        prior_verdict="rejected",
        rationale="The volume test left drawdown unchanged. Test a longer price breakout instead.",
    )
    prepare_trial(
        tmp_path / "next", plan=next_plan, warmup=warmup_next, previous=output, now=_at(days[-1]),
    )
    prepare_trial(
        tmp_path / "replicate", plan=next_plan, warmup=warmup_next, previous=output, now=_at(days[-1]),
    )
    frozen_request = shadow_request(tmp_path / "next")
    assert frozen_request == shadow_request(tmp_path / "replicate")
    assert m1._context(frozen_request)["context_sha256"] == frozen_request["context_sha256"]
    assert frozen_request["panel_start"] > feedback["window"][-1]

    def followup_worker(agent, request, *, runtime, worker_dir):
        assert agent == m1.BASELINE_AGENT
        assert request == frozen_request
        assert request["sequential_feedback"]["hypothesis_outcome"] == feedback["hypothesis_outcome"]
        assert request["evidence_ids"] == ["warmup", feedback["evidence_id"]]
        assert request["diagnostics"]["evidence_id"] == feedback["evidence_id"]
        assert request["diagnostics"]["candidate_minus_p0"] == feedback["comparison"]["candidate"]
        assert len(m1.canonical_json_bytes({"agent": agent, "request": request})) <= m1.MAX_REQUEST_BYTES
        for arm, scenarios in request["diagnostics"]["policy_diagnostics"].items():
            assert set(scenarios["base"].get("details", {})) == set(scenarios["stress"].get("details", {}))
            for scenario, packet in scenarios.items():
                assert packet["receipt_sha256"] == feedback["receipts"][arm][scenario]
                assert "signal_features" in packet["details"]
        return _response(request, next_plan)

    followup = propose_trial(tmp_path / "next", worker=followup_worker, now=_at(days[-1]))
    assert followup["prior_feedback"] == feedback
    assert followup["preregistration"]["evidence_ids"][-1] == feedback["evidence_id"]
    assert followup["candidate"]["breakout_sessions"] == 30


def test_shadow_does_not_admit_proposal_returned_after_open(tmp_path, price_volume_market_factory, monkeypatch):
    data = price_volume_market_factory()
    warmup, plan = _inputs(data, 205, 207)
    before_open = _at(data["sessions"][204])
    after_open = _at(data["sessions"][205], hour=15)
    prepare_trial(tmp_path, plan=plan, warmup=warmup, now=before_open)
    clock = iter([before_open, after_open, after_open])
    monkeypatch.setattr(shadow, "_now", lambda _: next(clock))

    def worker(agent, request, *, runtime, worker_dir):
        return _response(request, plan)

    with pytest.raises(ValueError, match="before the first session opens"):
        propose_trial(tmp_path, worker=worker)
    assert shadow_report(tmp_path)["status"] == "awaiting_proposal"
    with pytest.raises(ValueError, match="before the first session opens"):
        propose_trial(tmp_path, worker=worker)
    events = m1.CampaignJournal(tmp_path)
    assert len(events.read("dispatch_intent")) == len(events.read("worker_settled")) == 1
    assert events.read("shadow_registered") == []


def test_shadow_rejects_late_preregistration_and_preserves_coverage_gaps(tmp_path, price_volume_market_factory):
    data = price_volume_market_factory()
    warmup, plan = _inputs(data, 205, 207)
    first, second = data["sessions"][205:207]
    output = tmp_path / "trial"
    with pytest.raises(ValueError, match="before the first session opens"):
        register_trial(output, plan=plan, warmup=warmup, now=_at(first))
    register_trial(output, plan=plan, warmup=warmup, now=_at(data["sessions"][204]))
    with pytest.raises(ValueError, match="after their market close"):
        record_observation(output, observation=_observation(data, first), now=_at(first, hour=20))
    with pytest.raises(ValueError, match="earliest missing session"):
        record_observation(output, observation=_observation(data, second), now=_at(second))
    with pytest.raises(ValueError, match="source and feed"):
        record_observation(output, observation=_observation(data, first, "unapproved"), now=_at(first))
    incomplete = _observation(data, first)
    incomplete["bars"] = [bar for bar in incomplete["bars"] if bar["ticker"] != "BBB"]
    pending = record_observation(output, observation=incomplete, now=_at(first))
    assert pending["coverage_gaps"][0]["missing_symbols"] == ["BBB"]
    assert pending["next_session"]["date"] == first

    full = _observation(data, first)
    recorded = record_observation(output, observation=full, now=_at(first))
    assert record_observation(output, observation=full, now=_at(second)) == recorded
    full["bars"][0]["volume"] *= 2
    with pytest.raises(ValueError, match="cannot be replaced"):
        record_observation(output, observation=full, now=_at(first))


def test_empty_activity_is_inconclusive(tmp_path, price_volume_market_factory):
    data = price_volume_market_factory()
    warmup, plan = _inputs(data, 205, 207)
    output = tmp_path / "trial"
    register_trial(output, plan=plan, warmup=warmup, now=_at(data["sessions"][204]))
    for day in data["sessions"][205:207]:
        record_observation(output, observation=_observation(data, day), now=_at(day))
    feedback = settle_trial(output)["feedback"]
    assert feedback["hypothesis_outcome"]["verdict"] == "inconclusive"
    assert feedback["hypothesis_outcome"]["reason"] == "insufficient_closed_trades"


def test_opt_in_shadow_measures_ema_and_registers_a_receipt_informed_breakout(
    tmp_path, price_volume_market_factory, monkeypatch,
):
    data = price_volume_market_factory(
        tickers=("AAA",),
        close_overrides={("AAA", 219): 21.0, ("AAA", 220): 22.0},
        high_overrides={("AAA", 215): 23.0},
        open_overrides={("AAA", 220): 30.0},
        volume_overrides={("AAA", 219): 1_500.0},
    )
    warmup, plan = _inputs(data, 220, 240)
    days = data["sessions"][220:240]
    preopen = _at(warmup["observations"][-1]["date"])
    plan["change"] = {"entry_rule": "ema_cross"}
    plan["prediction"].update(
        rationale="Test whether a close crossing its EMA with volume adds trades below the breakout high.",
        metric="closed_trades", direction="increase", minimum_effect=1,
    )
    with pytest.raises(m1.InvalidWorkerOutput, match="allowed strategy grammar"):
        register_trial(tmp_path / "legacy", plan=plan, warmup=warmup, now=preopen)
    with pytest.raises(ValueError, match="JSON boolean"):
        prepare_trial(tmp_path / "invalid", plan={**plan, "alternative_entry": "true"}, warmup=warmup, now=preopen)
    plan["alternative_entry"] = True

    def choose_ema(agent, request, *, runtime, worker_dir):
        assert agent == m1.BASELINE_AGENT
        assert request["experiment_contract"] == m1.ENTRY_PROPOSAL_CONTRACT
        assert request["evaluation_packet"]["allowed_changes"]["entry_rule"] == ["breakout", "ema_cross"]
        schema = _openrouter_schema(request)
        assert "grounding" not in schema["properties"]
        assert schema["properties"]["changes"]["anyOf"][-1]["properties"]["entry_rule"]["enum"] == (
            "breakout", "ema_cross",
        )
        return _response(request, plan)

    output, replicate = tmp_path / "first", tmp_path / "replicate"
    for location in (output, replicate):
        prepare_trial(location, plan=plan, warmup=warmup, now=preopen)
        registered = propose_trial(location, worker=choose_ema, now=preopen)
        assert registered["candidate"] == {**registered["incumbent"], "entry_rule": "ema_cross"}
        assert registered["search"] != registered["candidate"]
        for day in days:
            record_observation(location, observation=_observation(data, day), now=_at(day))

    evaluate = m1.evaluate_policy
    attempted = []

    def interrupt(data, policy, *, start, end, friction_scenario):
        attempted.append((policy, friction_scenario.scenario_id))
        if len(attempted) == 2:
            raise KeyboardInterrupt
        return evaluate(data, policy, start=start, end=end, friction_scenario=friction_scenario)

    monkeypatch.setattr(m1, "evaluate_policy", interrupt)
    with pytest.raises(KeyboardInterrupt):
        settle_trial(output)
    restored = tmp_path / "restored"
    restored.mkdir()
    with sqlite3.connect(output / "events.sqlite3") as original, sqlite3.connect(restored / "events.sqlite3") as copy:
        original.backup(copy)
        assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert shadow_report(restored) == shadow_report(output)
    result = settle_trial(restored)
    assert attempted.count((m1.PolicySpec(), "base")) == 1
    assert settle_trial(restored) == result
    assert len(attempted) == 7  # Six successful backtests and one interrupted attempt.

    monkeypatch.setattr(m1, "evaluate_policy", evaluate)
    assert m1.canonical_json_bytes(settle_trial(replicate)) == m1.canonical_json_bytes(result)
    feedback = result["feedback"]
    journal = m1.CampaignJournal(restored)
    for event in journal.read("policy_evaluated"):
        receipt = event["payload"]["result"]
        arm, scenario = event["payload"]["event_id"].split(":")
        assert feedback["receipts"][arm][scenario] == event["payload"]["result_sha256"] == m1.content_hash(receipt)
        buys = [fill for fill in receipt["fills"] if fill["side"] == "BUY"]
        if arm == "candidate":
            assert len(buys) == 1
            assert buys[0]["date"] == days[0]
            assert buys[0]["reference_price"] == 30.0
        if arm == "incumbent":
            assert buys == []
    assert feedback["hypothesis_outcome"]["reason"] == "insufficient_closed_trades"

    next_warmup, next_plan = _inputs(data, 240, 260)
    next_plan.update(
        alternative_entry=True, search_seed=19, change={"breakout_sessions": 10},
        evidence_ids=["warmup", feedback["evidence_id"]],
    )
    next_plan["prediction"].update(
        prior_verdict="inconclusive",
        rationale="The EMA opened one trade and P0 opened none. Test a shorter breakout to increase P0 activity.",
    )
    after = _at(days[-1])
    with pytest.raises(ValueError, match="different candidate"):
        register_trial(
            tmp_path / "repeat", plan={**next_plan, "change": plan["change"]},
            warmup=next_warmup, previous=restored, now=after,
        )
    next_trial = tmp_path / "next"
    prepare_trial(next_trial, plan=next_plan, warmup=next_warmup, previous=restored, now=after)

    def choose_breakout(agent, request, *, runtime, worker_dir):
        assert request["sequential_feedback"]["candidate"] == result["candidate"]
        assert request["panel_start"] > feedback["window"][-1]
        assert request["diagnostics"]["policy_diagnostics"]["candidate"]["base"]["receipt_sha256"] == (
            feedback["receipts"]["candidate"]["base"]
        )
        return _response(request, next_plan)

    next_result = propose_trial(next_trial, worker=choose_breakout, now=after)
    assert next_result["candidate"] == {**registered["incumbent"], "breakout_sessions": 10}
    assert next_result["search"] == registered["candidate"]  # This seed draws the legal EMA neighbor.

    with sqlite3.connect(restored / "events.sqlite3") as altered:
        altered.execute("DROP TRIGGER events_no_update")
        altered.execute(
            "UPDATE events SET payload_json = json_set(payload_json, '$.result.status', 'incomplete') "
            "WHERE event_type = 'policy_evaluated' AND json_extract(payload_json, '$.event_id') = 'candidate:base'"
        )
    with pytest.raises(m1.CampaignBlocked, match="receipt or diagnostics changed"):
        prepare_trial(tmp_path / "bad-prior", plan=next_plan, warmup=next_warmup, previous=restored, now=after)


def test_shadow_restart_never_repeats_an_unsettled_dispatch(tmp_path, price_volume_market_factory):
    data = price_volume_market_factory()
    warmup, plan = _inputs(data, 220, 222)
    preopen = _at(data["sessions"][219])
    prepare_trial(tmp_path, plan={**plan, "alternative_entry": True}, warmup=warmup, now=preopen)

    def interrupted(agent, request, *, runtime, worker_dir):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        propose_trial(tmp_path, worker=interrupted, now=preopen)
    with pytest.raises(m1.UncertainDispatch, match="never redispatch"):
        propose_trial(tmp_path, worker=interrupted, now=preopen)
    journal = m1.CampaignJournal(tmp_path)
    assert len(journal.read("dispatch_intent")) == 1
    assert journal.read("shadow_registered") == []


def test_alpaca_collector_limits_read_to_registered_finalized_session():
    day = "2026-12-24"
    trial = {
        "source": SOURCE, "symbols": ["AAA", "SPY"],
        "next_session": {"date": day, "open": f"{day}T14:30:00+00:00", "close": f"{day}T18:00:00+00:00"},
    }
    calls = []
    def respond(request):
        calls.append(request)
        assert request.url.host == "data.alpaca.markets"
        assert request.url.path == "/v2/stocks/bars"
        assert request.method == "GET"
        assert request.url.params["symbols"] == "AAA,SPY"
        assert request.url.params["start"].startswith(day)
        assert request.url.params["end"].startswith(f"{day}T18:30")
        assert request.url.params["feed"] == "iex"
        return httpx.Response(200, json={"bars": {"SPY": [
            {"t": f"{day}T05:00:00Z", "o": 21, "h": 22, "l": 20, "c": 21.5, "v": 100},
        ]}})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ValueError, match="30 minutes"):
            observation(client, trial, _at(day, 18) + timedelta(minutes=29))
        result = observation(client, trial, _at(day, 19))
    assert len(calls) == 1
    assert result == {
        "source": SOURCE, "date": day,
        "bars": [{"ticker": "SPY", "open": 21, "high": 22, "low": 20, "close": 21.5, "volume": 100}],
    }
