from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import core.price_volume_agents as agents
from core.price_volume_research import PolicySpec, prepare_research_prefix


def _usage(input_tokens: int = 100, output_tokens: int = 25) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": 20,
        "output_tokens": output_tokens,
    }


@pytest.fixture
def research_data(synthetic_research_bundle, tmp_path):
    prefix = tmp_path / "research-prefix"
    prepare_research_prefix(synthetic_research_bundle, prefix, end="2024-12-31")
    return prefix


def _prediction(request, rationale="The proposed change should increase annualized return."):
    prior = request.get("sequential_feedback")
    return {
        "rationale": rationale,
        "metric": "cagr",
        "direction": "increase",
        "minimum_effect": 0.001,
        "prior_verdict": None if prior is None else prior["hypothesis_outcome"]["verdict"],
    }


def _cited_evidence(request):
    prior = request.get("sequential_feedback")
    return request["evidence_ids"][:1] if prior is None else [prior["evidence_id"]]


def _proposal(request: dict, *, parent_hash: str | None = None, parent_policy: PolicySpec | None = None) -> dict:
    parent = parent_policy or PolicySpec()
    choices = {
        "breakout_sessions": [10, 20, 30, 40, 50, 60],
        "volume_multiplier": [1, 1.25, 1.5, 1.75, 2],
        "exit_sessions": [5, 10, 20],
    }
    current = agents.policy_primitive(parent)
    key = next(name for name, values in choices.items() if any(value != current[name] for value in values))
    measured = request.get("sequential_feedback")
    prior_values = measured["policy"] if measured else None
    value = next(
        value for value in choices[key]
        if value != current[key] and (prior_values is None or value != PolicySpec().breakout_sessions)
    )
    return {
        "parent_policy_hash": parent_hash or agents.policy_hash(parent),
        "context_sha256": request["context_sha256"],
        "changes": {key: value},
        "evidence_ids": _cited_evidence(request),
        "prediction": _prediction(request),
    }


def _scripted_worker(agent: dict, request: dict, *, runtime: dict, worker_dir: Path) -> dict:
    if request["phase"] == "self_revision":
        marker = f"revision-{request['generation']}"
        response = {
            "instruction": f"{agent['instruction']}\n{marker}",
            "research_notes": f"Notes {marker}; evidence {request['evidence_ids'][0]}",
            "parent_agent_hash": agents.agent_hash(agent),
            "evidence_ids": request["evidence_ids"][:1],
            "rationale": f"Use the supplied development evidence in {marker}.",
        }
    else:
        if request["phase"] == "sequential_research":
            parent_hash = request["allowed_parent_policy_hashes"][-1]
            if request["sequential_feedback"] is None or request["sequential_feedback"].get("policy") is None:
                parent = PolicySpec()
            else:
                parent = PolicySpec(**request["sequential_feedback"]["policy"])
            response = _proposal(request, parent_hash=parent_hash, parent_policy=parent)
        else:
            response = _proposal(request)
    return {"status": "complete", "response": response, "usage": _usage()}


def _fake_evaluation(_data, policy, *, start, end, friction_scenario):
    returns = {
        (20, 1.5, 10): 0.01,
        (10, 1.5, 10): 0.02,
        (20, 2.0, 10): 0.03,
        (20, 1.5, 5): 0.04,
        (20, 1.25, 10): 0.025,
    }
    key = (policy.breakout_sessions, float(policy.volume_multiplier), policy.exit_sessions)
    cagr = returns.get(key, 0.005)
    return {
        "status": "complete",
        "start": start,
        "end": end,
        "metrics": {
            "initial_equity": 100_000.0,
            "final_equity": 100_000.0 * (1 + cagr),
            "total_return": cagr,
            "cagr": cagr,
            "max_drawdown": 0.1,
            "closed_trade_count": 1,
            "win_rate": 1.0,
            "realized_pnl": 1_000.0,
            "unrealized_pnl": 0.0,
            "mean_exposure": 0.2,
            "turnover": 0.5,
            "friction_costs": {"spread_usd": 5.0, "market_impact_usd": 5.0, "commission_usd": 0.0},
        },
        "coverage_warnings": {},
        "benchmark": {"total_return": 0.2},
    }


def _test_runtime(root: Path) -> dict:
    counter = iter(range(1_000))

    def worker_dir_factory() -> Path:
        directory = root / f"worker-{next(counter)}"
        directory.mkdir()
        return directory

    return {
        "codex_executable": "injected-worker",
        "source_root": str(Path(__file__).resolve().parents[1]),
        "model": agents.MODEL_ID,
        "reasoning_effort": agents.REASONING_EFFORT,
        "worker_dir_factory": worker_dir_factory,
        "cleanup_worker_dirs": True,
    }


def test_strategy_proposal_binds_policy_context_and_evidence():
    context = {"context_sha256": "a" * 64, "evidence_ids": ["p0:base", "p0:stress"]}
    response = {
        "parent_policy_hash": agents.policy_hash(PolicySpec()),
        "context_sha256": context["context_sha256"],
        "changes": {"breakout_sessions": 30},
        "evidence_ids": ["p0:base"],
        "prediction": "The longer breakout will reduce false breaks.",
    }

    policy = agents.validate_strategy_proposal(response, context=context)

    assert policy == PolicySpec(breakout_sessions=30)
    response["changes"] = {"breakout_sessions": 30, "exit_sessions": 5}
    with pytest.raises(agents.InvalidWorkerOutput, match="exactly one"):
        agents.validate_strategy_proposal(response, context=context)
    response["changes"] = {"breakout_sessions": 30}
    response["evidence_ids"] = ["not-supplied"]
    with pytest.raises(agents.InvalidWorkerOutput, match="evidence"):
        agents.validate_strategy_proposal(response, context=context)


def test_agent_revision_is_parent_bound_evidence_backed_and_bounded():
    parent = dict(agents.BASELINE_AGENT)
    response = {
        "instruction": parent["instruction"] + " Apply the lesson.",
        "research_notes": "A note from the measured development receipt.",
        "parent_agent_hash": agents.agent_hash(parent),
        "evidence_ids": ["dev:1"],
        "rationale": "The cited development evidence supports the instruction change.",
    }
    revised = agents.validate_agent_revision(response, parent=parent, evidence_ids=frozenset({"dev:1"}))
    assert revised["parent_agent_hash"] == agents.agent_hash(parent)
    assert agents.agent_hash(revised) != agents.agent_hash(parent)
    response["parent_agent_hash"] = "0" * 64
    with pytest.raises(agents.InvalidWorkerOutput, match="parent"):
        agents.validate_agent_revision(response, parent=parent, evidence_ids=frozenset({"dev:1"}))


def test_codex_argv_is_pinned_ephemeral_read_only_and_tool_restricted(tmp_path):
    schema = tmp_path / "response.schema.json"
    argv = agents.build_codex_argv(executable="codex", worker_dir=tmp_path, schema_path=schema)

    assert argv[:3] == ["codex", "exec", "--ephemeral"]
    assert "--ignore-user-config" in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert argv[argv.index("--model") + 1] == agents.MODEL_ID
    assert argv.count("--disable") == len(agents.DISABLED_FEATURES)
    assert 'web_search="disabled"' in argv
    with pytest.raises(ValueError, match="immutable"):
        agents.build_codex_argv(
            executable="codex", worker_dir=tmp_path, schema_path=schema, model="another-model"
        )


def test_jsonl_parser_distinguishes_metered_bad_json_and_tool_events():
    events = b"\n".join(
        (
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "{"}}).encode(),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 3}}).encode(),
        )
    )
    parsed = agents._parse_worker_jsonl(events)
    assert parsed["status"] == "malformed_response"
    assert parsed["usage"] == {"input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 3}

    unexpected = b'{"type":"item.started","item":{"type":"shell_command"}}'
    parsed_unexpected = agents._parse_worker_jsonl(unexpected)
    assert parsed_unexpected["status"] == "unexpected_event"
    assert parsed_unexpected["unexpected_events"] == ["item:shell_command"]

    multiple_turns = b"\n".join(
        (
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 3}}).encode(),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 5, "cached_input_tokens": 1, "output_tokens": 4}}).encode(),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}}).encode(),
        )
    )
    assert agents._parse_worker_jsonl(multiple_turns)["usage"] == {
        "input_tokens": 15, "cached_input_tokens": 3, "output_tokens": 7
    }

    zero_usage = b"\n".join(
        (
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}}).encode(),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}}).encode(),
        )
    )
    assert agents._parse_worker_jsonl(zero_usage)["usage"] is None

    missing_second_usage = b"\n".join(
        (
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 3}}).encode(),
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}}).encode(),
            json.dumps({"type": "turn.completed"}).encode(),
        )
    )
    parsed_missing = agents._parse_worker_jsonl(missing_second_usage)
    assert parsed_missing["status"] == "complete"
    assert parsed_missing["usage"] is None


def test_dispatch_replay_does_not_repeat_settled_work_and_uncertain_intent_blocks(tmp_path):
    journal = agents.CampaignJournal(tmp_path / "settled", create_identity={"test": 1})
    calls = []
    runtime = {"worker_dir_factory": lambda: tmp_path / "worker"}
    (tmp_path / "worker").mkdir()
    worker = lambda *args, **kwargs: calls.append(1) or {"status": "complete", "response": {}, "usage": _usage()}
    request = {"phase": "research"}
    first = agents._dispatch_once(
        journal, call_id="call-1", agent=agents.BASELINE_AGENT, request=request,
        runtime=runtime, worker=worker,
    )
    second = agents._dispatch_once(
        journal, call_id="call-1", agent=agents.BASELINE_AGENT, request=request,
        runtime=runtime, worker=worker,
    )
    assert first == second
    assert len(calls) == 1

    uncertain = agents.CampaignJournal(tmp_path / "uncertain", create_identity={"test": 2})
    request_hash = hashlib.sha256(agents.canonical_json_bytes(request)).hexdigest()
    uncertain.append("reserved", {"call_id": "lost", "request_sha256": request_hash})
    uncertain.append(
        "dispatch_intent",
        {
            "call_id": "lost",
            "request_sha256": request_hash,
            "request": request,
            "agent": agents.BASELINE_AGENT,
            "agent_hash": agents.agent_hash(agents.BASELINE_AGENT),
            "model": agents.MODEL_ID,
            "reasoning_effort": agents.REASONING_EFFORT,
        },
    )
    with pytest.raises(agents.UncertainDispatch, match="never redispatch"):
        agents._dispatch_once(
            uncertain, call_id="lost", agent=agents.BASELINE_AGENT, request=request,
            runtime=runtime, worker=worker,
        )
    assert len(calls) == 1


def test_acceptance_requires_one_basis_point_complete_valid_and_token_bounded():
    incumbent = {
        "all_valid": True,
        "all_comparable": True,
        "research_score": {"research_score": 0.02},
        "usage": {"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 10},
    }
    candidate = {
        "all_valid": True,
        "all_comparable": True,
        "research_score": {"research_score": 0.0201},
        "usage": {"input_tokens": 100, "output_tokens": 25, "cached_input_tokens": 15},
    }
    assert agents.decide_acceptance(incumbent, candidate)["decision"] == "accepted"
    candidate["usage"]["output_tokens"] = 51
    assert agents.decide_acceptance(incumbent, candidate)["reason"] == "selection_token_budget_exceeded"
    candidate["usage"]["output_tokens"] = 20
    candidate["research_score"]["research_score"] = 0.02009
    assert agents.decide_acceptance(incumbent, candidate)["reason"] == "insufficient_selection_gain"
    candidate["research_score"]["research_score"] = None
    candidate["all_comparable"] = False
    assert agents.decide_acceptance(incumbent, candidate)["reason"] == "incomplete_or_incomparable_selection"


def test_scripted_campaign_runs_fixed_call_budget_with_real_synthetic_evaluator(
    synthetic_research_bundle: Path, research_data: Path, tmp_path: Path
):
    calls = []

    def worker(agent, request, *, runtime, worker_dir):
        calls.append((agents.agent_hash(agent), request))
        return _scripted_worker(agent, request, runtime=runtime, worker_dir=worker_dir)

    output = tmp_path / "campaign-real-evaluator"
    report = agents.run_campaign(
        output, data_root=research_data, worker=worker, runtime=_test_runtime(tmp_path)
    )

    assert report["status"] == "awaiting_audit"
    assert report["dispatch_count"] == 23
    assert report["audit_decision"] is None
    assert not agents.CampaignJournal(output).read("audit_started")
    report = agents.audit_campaign(
        output, audit_data_root=synthetic_research_bundle, worker=worker, runtime=_test_runtime(tmp_path)
    )
    assert report["status"] == "complete"
    audit_packets = [
        request for _, request in calls if request.get("panel_id") == "audit"
    ]
    assert len(audit_packets) == 4
    assert all(request["evaluation_packet"]["panel_id"] == "development" for request in audit_packets)
    assert all(request["evidence_ids"] == ["p0:development:base", "p0:development:stress"] for request in audit_packets)
    assert report["dispatch_count"] == agents.NORMAL_DISPATCH_BUDGET == 27
    assert report["genuine_model_outputs"] is False
    assert report["agent_improvement_observed_on_audit"] is False
    assert report["p0_preflight"]["complete"] is True
    assert len(calls) == 27
    assert [event["payload"]["decision"] for event in agents.CampaignJournal(output).read() if event["event_type"] == "generation_decision"] == [
        "retain", "retain", "retain"
    ]

    agents.run_campaign(
        output, data_root=research_data, worker=worker, runtime=_test_runtime(tmp_path)
    )
    resumed = agents.audit_campaign(
        output, audit_data_root=synthetic_research_bundle, worker=worker, runtime=_test_runtime(tmp_path)
    )
    assert resumed == report
    assert resumed["dispatch_count"] == 27
    assert len(calls) == 27
    assert (output / "events.sqlite3").is_file()
    assert (output / "report.json").is_file()


def test_incomplete_p0_blocks_worker_before_any_dispatch(
    synthetic_research_bundle: Path, research_data: Path, tmp_path: Path, monkeypatch
):
    real_evaluator = agents.evaluate_policy

    def incomplete_reference(data, policy, *, start, end, friction_scenario):
        if start == "2023-01-03":
            return {
                "status": "incomplete",
                "start": start,
                "end": end,
                "incomplete_date": "2023-08-28",
                "incomplete_reason": "missing_or_invalid_held_symbol_bar",
                "missing_observation": {"ticker": "WBA", "date": "2023-08-28"},
                "last_valuation_date": "2023-08-27",
                "metrics": None,
            }
        return real_evaluator(
            data, policy, start=start, end=end, friction_scenario=friction_scenario
        )

    monkeypatch.setattr(agents, "evaluate_policy", incomplete_reference)
    calls = []

    def forbidden_worker(*args, **kwargs):
        calls.append((args, kwargs))
        pytest.fail("incomplete P0 must block before inference")

    output = tmp_path / "campaign-p0-blocked"
    report = agents.run_campaign(
        output, data_root=research_data, worker=forbidden_worker,
        runtime=_test_runtime(tmp_path),
    )

    assert report["status"] == "blocked_incomplete_p0"
    assert report["dispatch_count"] == 0
    assert report["genuine_model_outputs"] is False
    assert calls == []
    assert report["blocked_reason"]["incomplete_receipts"]


def test_incomplete_a0_selection_blocks_self_revision_and_later_calls(
    synthetic_research_bundle: Path, research_data: Path, tmp_path: Path, monkeypatch
):
    real_evaluator = agents.evaluate_policy

    def incomplete_candidate_selection(data, policy, *, start, end, friction_scenario):
        if start == "2023-01-03" and policy != PolicySpec():
            return {
                "status": "incomplete",
                "start": start,
                "end": end,
                "incomplete_date": "2024-03-15",
                "incomplete_reason": "missing_or_invalid_held_symbol_bar",
                "metrics": None,
                "coverage_warnings": {},
            }
        return real_evaluator(
            data, policy, start=start, end=end, friction_scenario=friction_scenario
        )

    monkeypatch.setattr(agents, "evaluate_policy", incomplete_candidate_selection)
    calls = []

    def worker(agent, request, *, runtime, worker_dir):
        calls.append((agents.agent_hash(agent), request))
        return _scripted_worker(agent, request, runtime=runtime, worker_dir=worker_dir)

    output = tmp_path / "campaign-a0-selection-incomplete"
    report = agents.run_campaign(
        output, data_root=research_data, worker=worker,
        runtime=_test_runtime(tmp_path),
    )

    assert report["status"] == "blocked_incomplete_a0_selection"
    assert report["dispatch_count"] == 4
    assert len(calls) == 4
    assert all(request["phase"] == "research" for _, request in calls)
    assert not any(request["phase"] == "self_revision" for _, request in calls)
    assert report["blocked_reason"]["incomparable_proposals"]


def test_resume_identity_includes_fill_primitive_hash(
    synthetic_research_bundle: Path, research_data: Path, tmp_path: Path, monkeypatch
):
    from core.price_volume_research import load_existing_data

    fill_path = Path(__file__).resolve().parents[1] / "core" / "backtest_fills.py"
    source_hashes = agents._campaign_source_hashes()
    assert source_hashes["core/backtest_fills.py"] == agents.file_hash(fill_path)

    data = load_existing_data(research_data)
    identity = json.loads(agents.canonical_json_bytes(agents._campaign_identity(research_data, data)))
    identity["codex_executable"] = "injected-worker"
    identity["worker_kind"] = "scripted_worker"
    output = tmp_path / "campaign-fill-hash-identity"
    agents.CampaignJournal(output, create_identity=identity)

    changed = dict(source_hashes)
    changed["core/backtest_fills.py"] = "0" * 64
    monkeypatch.setattr(agents, "_campaign_source_hashes", lambda: changed)
    called = []

    def forbidden_worker(*args, **kwargs):
        called.append(True)
        pytest.fail("changed evaluator dependency must block before dispatch")

    with pytest.raises(agents.CampaignBlocked, match="identity changed"):
        agents.run_campaign(
            output, data_root=research_data, worker=forbidden_worker,
            runtime=_test_runtime(tmp_path),
        )
    assert called == []


def test_accepted_revisions_bind_to_later_research_and_self_revision(
    synthetic_research_bundle: Path, research_data: Path, tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(agents, "evaluate_policy", _fake_evaluation)
    calls = []

    def worker(agent, request, *, runtime, worker_dir):
        calls.append({"agent": dict(agent), "request": request})
        if request["phase"] == "self_revision":
            generation = request["generation"]
            note = f"R{generation}"
            response = {
                "instruction": f"{agent['instruction']}\nRevision {generation}.",
                "research_notes": note,
                "parent_agent_hash": agents.agent_hash(agent),
                "evidence_ids": request["evidence_ids"][:1],
                "rationale": f"Revise using the measured development evidence for generation {generation}.",
            }
        else:
            sequential = request["phase"] == "sequential_research"
            if sequential:
                parent_hash = request["allowed_parent_policy_hashes"][-1]
                feedback = request["sequential_feedback"]
                parent = PolicySpec() if feedback is None or feedback.get("policy") is None else PolicySpec(**feedback["policy"])
            else:
                parent_hash = agents.policy_hash(PolicySpec())
                parent = PolicySpec()
            notes = agent["research_notes"]
            preferred = (
                {"breakout_sessions": 10}
                if not notes
                else {"volume_multiplier": 2.0}
                if "R1" in notes
                else {"exit_sessions": 5}
                if "R2" in notes
                else {"volume_multiplier": 1.25}
            )
            if preferred.get("breakout_sessions") == parent.breakout_sessions or preferred.get("volume_multiplier") == parent.volume_multiplier or preferred.get("exit_sessions") == parent.exit_sessions:
                preferred = next(
                    change
                    for change in (
                        {"breakout_sessions": 10 if parent.breakout_sessions != 10 else 30},
                        {"volume_multiplier": 2.0 if parent.volume_multiplier != 2.0 else 1.25},
                        {"exit_sessions": 5 if parent.exit_sessions != 5 else 20},
                    )
                    if next(iter(change.items()))[1] != agents.policy_primitive(parent)[next(iter(change))]
                )
            response = {
                "parent_policy_hash": parent_hash,
                "context_sha256": request["context_sha256"],
                "changes": preferred,
                "evidence_ids": _cited_evidence(request),
                "prediction": _prediction(request),
            }
        return {"status": "complete", "response": response, "usage": _usage()}

    output = tmp_path / "campaign-recursion"
    report = agents.run_campaign(
        output, data_root=research_data, worker=worker, runtime=_test_runtime(tmp_path)
    )
    assert report["status"] == "awaiting_audit"
    report = agents.audit_campaign(
        output, audit_data_root=synthetic_research_bundle, worker=worker, runtime=_test_runtime(tmp_path)
    )
    decisions = [
        event["payload"]
        for event in agents.CampaignJournal(output).read()
        if event["event_type"] == "generation_decision"
    ]
    assert [item["decision"] for item in decisions] == ["accepted", "accepted", "retain"]
    assert report["final_agent_hash"] != agents.agent_hash(agents.BASELINE_AGENT)
    assert report["audit_decision"]["agent_improvement_observed_on_audit"] is False
    assert report["audit_decision"]["scripted_gate_outcome"] == "accepted"
    assert report["agent_improvement_observed_on_audit"] is False

    gen2_revision = next(call for call in calls if call["request"]["phase"] == "self_revision" and call["request"]["generation"] == 2)
    assert "R1" in gen2_revision["agent"]["research_notes"]
    gen2_research = next(
        call for call in calls
        if call["agent"]["research_notes"] == "R2"
        and call["request"]["phase"] == "research"
        and call["request"]["panel_id"] == "development"
    )
    gen3_revision = next(call for call in calls if call["request"]["phase"] == "self_revision" and call["request"]["generation"] == 3)
    assert gen2_revision["agent"]["research_notes"] == "R1"
    assert gen2_research["agent"]["research_notes"] == "R2"
    assert agents.agent_hash(gen2_research["agent"]) == agents.agent_hash(gen3_revision["agent"])
    assert "selection_verdict" in gen2_revision["request"]
    assert "selection_research_score" not in gen2_revision["request"]
    assert "audit" not in json.dumps(gen2_revision["request"], sort_keys=True).lower()
    seq_second = next(call for call in calls if call["request"]["phase"] == "sequential_research" and call["request"]["proposal_index"] == 2)
    feedback = seq_second["request"]["sequential_feedback"]
    sequential_baseline = seq_second["request"]["evaluation_packet"]["p0_results"]
    assert set(sequential_baseline) == {"base", "stress"}
    assert all(result["status"] == "complete" and result["metrics"]["cagr"] is not None
               for result in sequential_baseline.values())
    assert feedback is not None
    assert feedback["valid"] is True
    assert feedback["scenario_metrics"]["base"]["cagr"] is not None


def test_failed_turn_diagnostics_are_retained_and_bounded():
    event = {"type": "turn.failed", "error": {"message": "saved failure detail"}}
    result = agents._parse_worker_jsonl(json.dumps(event).encode())
    assert result["status"] == "unexpected_event"
    assert result["usage"] is None
    assert json.loads(result["failure_events"][0]["raw_event"]) == event
    previous_metered_turn = json.dumps({"type": "turn.completed", "usage": _usage()}).encode()
    result = agents._parse_worker_jsonl(previous_metered_turn + b"\n" + json.dumps(event).encode())
    assert result["usage"] is None
    oversized = {"type": "turn.failed", "error": {"message": "x" * 20000}}
    result = agents._parse_worker_jsonl(json.dumps(oversized).encode())
    assert result["failure_events"][0]["truncated"] is True
    assert len(result["failure_events"][0]["raw_event"].encode()) <= 8192


def test_top_level_error_cannot_be_hidden_by_a_later_metered_completion():
    error = {"type": "error", "message": "saved top-level failure detail"}
    events = b"\n".join((
        json.dumps(error).encode(),
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}}).encode(),
        json.dumps({"type": "turn.completed", "usage": _usage()}).encode(),
    ))
    result = agents._parse_worker_jsonl(events)
    assert result["status"] == "unexpected_event"
    assert result["usage"] is None
    assert result["unexpected_events"] == ["error"]
    assert json.loads(result["failure_events"][0]["raw_event"]) == error


def test_report_marks_unknown_usage_unevaluated_audit_and_retrospective_scope(tmp_path):
    output = tmp_path / "unknown-usage"
    identity = {"worker_kind": "codex_cli", "input_hashes": {"bundle_manifest.json": "0444e4f64dcffe1e74d0d8c18ce4a36ad0edd905ca63370399071558f93c93dc"}}
    journal = agents.CampaignJournal(output, create_identity=identity)
    journal.append("dispatch_intent", {"call_id": "known"})
    journal.append("worker_settled", {"call_id": "known", "result": {"status": "complete", "usage": _usage()}})
    journal.append("dispatch_intent", {"call_id": "unknown"})
    journal.append("worker_settled", {"call_id": "unknown", "result": {"status": "unexpected_event", "usage": None}})
    report = agents.campaign_report(output)
    assert report["optimization_usage"] is None
    assert report["recorded_usage_subtotal"] == _usage()
    assert report["usage_complete"] is False
    assert report["agent_improvement_observed_on_audit"] is None
    assert "retrospectively filtered" in report["universe_interpretation"].lower()
    agents._write_campaign_report(output, report)
    summary = (output / "report.md").read_text(encoding="utf-8").lower()
    assert "unknown" in summary and "not evaluated" in summary
    assert "retrospectively filtered" in summary


def test_report_preserves_known_usage_and_zero_dispatch_semantics(tmp_path):
    output = tmp_path / "known-usage"
    journal = agents.CampaignJournal(output, create_identity={"worker_kind": "codex_cli"})
    initial = agents.campaign_report(output)
    assert initial["usage_complete"] is True
    assert initial["optimization_usage"] == {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    journal.append("dispatch_intent", {"call_id": "known"})
    journal.append("worker_settled", {"call_id": "known", "result": {"status": "complete", "usage": _usage()}})
    report = agents.campaign_report(output)
    assert report["usage_complete"] is True
    assert report["optimization_usage"] == _usage()
    assert report["agent_improvement_observed_on_audit"] is None
    journal.append("dispatch_intent", {"call_id": "unsettled"})
    assert agents.campaign_report(output)["optimization_usage"] is None


def test_invalid_usage_and_incomparable_audit_are_not_presented_as_complete(tmp_path):
    output = tmp_path / "invalid-usage"
    journal = agents.CampaignJournal(output, create_identity={"worker_kind": "codex_cli"})
    journal.append("dispatch_intent", {"call_id": "invalid"})
    journal.append("worker_settled", {"call_id": "invalid", "result": {"status": "complete", "usage": {"input_tokens": 1}}})
    journal.append("audit_decision", {"reason": "incomplete_or_incomparable_selection", "score_gain": None})
    report = agents.campaign_report(output)
    assert report["status"] == "blocked_worker"
    assert report["optimization_usage"] is None
    assert report["agent_improvement_observed_on_audit"] is None


def test_audit_requires_frozen_policy_before_loading_inputs(tmp_path, monkeypatch):
    output = tmp_path / "unfrozen"
    agents.CampaignJournal(output, create_identity={})
    def unexpected_loader(*_args):
        pytest.fail("audit data opened before freeze")
    monkeypatch.setattr(agents, "load_existing_data", unexpected_loader)
    with pytest.raises(agents.CampaignBlocked, match="before accessing audit"):
        agents.audit_campaign(output, audit_data_root=tmp_path / "holdback")


def test_follow_up_must_cite_previous_result_and_acknowledge_verdict():
    context = {
        "context_sha256": "a" * 64,
        "hypothesis_contract": agents.HYPOTHESIS_CONTRACT,
        "evidence_ids": ["p0:base", "previous:receipt"],
        "sequential_feedback": {
            "evidence_id": "previous:receipt", "policy": agents.policy_primitive(PolicySpec(breakout_sessions=10)),
            "hypothesis_outcome": {"verdict": "rejected"},
        },
    }
    output = _proposal(context)
    assert agents.validate_strategy_proposal(output, context=context)
    output["evidence_ids"] = ["p0:base"]
    with pytest.raises(agents.InvalidWorkerOutput, match="cite and acknowledge"):
        agents.validate_strategy_proposal(output, context=context)
    output["evidence_ids"] = ["previous:receipt"]
    output["prediction"]["prior_verdict"] = "supported"
    with pytest.raises(agents.InvalidWorkerOutput, match="cite and acknowledge"):
        agents.validate_strategy_proposal(output, context=context)


def test_approved_responses_direct_dispatch_is_tool_free_and_caps_tokens(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import openai

    from core.price_volume_model import budget_reservation, invoke_responses, load_model_approval

    approval_path = tmp_path / "approval.json"
    approval_path.write_text(json.dumps({
        "model": "gpt-5-mini-2025-08-07", "input_tokens_per_call": 400,
        "output_tokens_per_call": 100, "total_tokens": 1_000, "input_usd_per_million": "1",
        "output_usd_per_million": "10", "total_usd": "0.0028",
        "seconds_per_call": 2, "total_worker_seconds": 4,
    }), encoding="utf-8")
    approval = load_model_approval(approval_path)
    assert budget_reservation(approval, 1)["cost_upper_bound_usd"] == "0.0014"
    with pytest.raises(agents.CampaignBlocked, match="cannot reserve"):
        budget_reservation(approval, 2)
    for field, limit in (("total_tokens", 999), ("total_usd", "0.0027"), ("total_worker_seconds", 3)):
        with pytest.raises(agents.CampaignBlocked, match="cannot reserve"):
            budget_reservation({**approval, field: limit}, 1)

    seen = []
    count_result = SimpleNamespace(input_tokens=300)

    async def count(**kwargs):
        seen.append(("count", kwargs))
        return count_result

    async def create(**kwargs):
        seen.append(("create", kwargs))
        return SimpleNamespace(
            id="response-fixture", model=approval["model"], status="completed",
            output=[SimpleNamespace(type="message")], output_text='{"ok": true}',
            usage=SimpleNamespace(input_tokens=300, output_tokens=20,
                                  input_tokens_details=SimpleNamespace(cached_tokens=0)),
        )

    class FakeClient:
        async def __aenter__(self):
            return SimpleNamespace(
                responses=SimpleNamespace(input_tokens=SimpleNamespace(count=count), create=create),
            )

        async def __aexit__(self, *_args):
            pass

    def client(**kwargs):
        assert kwargs["max_retries"] == 0
        return FakeClient()

    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    monkeypatch.setattr(openai, "AsyncOpenAI", client)
    request = {"phase": "sequential_research"}
    runtime = {"approval": approval, "reasoning_effort": "medium"}
    result = invoke_responses(agents.BASELINE_AGENT, request, runtime=runtime, worker_dir=tmp_path)
    assert result["response"] == {"ok": True}
    assert result["usage"]["output_tokens"] == 20
    assert [name for name, _ in seen] == ["count", "create"]
    assert seen[0][1]["tools"] == seen[1][1]["tools"] == []
    assert seen[1][1]["max_output_tokens"] == 100
    assert seen[1][1]["store"] is False
    count_result.input_tokens = 401
    seen.clear()
    result = invoke_responses(agents.BASELINE_AGENT, request, runtime=runtime, worker_dir=tmp_path)
    assert result["status"] == "input_limit"
    assert [name for name, _ in seen] == ["count"]


def test_complete_bar_bundle_can_run_as_labeled_retrospective_input(synthetic_research_bundle, tmp_path):
    import sqlite3
    from contextlib import closing

    from core.price_volume_research import load_existing_data, research_prefix_digest, retrospective_universe

    database = synthetic_research_bundle / "pit_bundle.sqlite3"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "UPDATE dataset_metadata SET value = 'price_volume_complete_bar_subset_v1' WHERE key = 'bundle_kind'"
        )
        connection.commit()
    manifest_path = synthetic_research_bundle / "bundle_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["bundle_sha256"] = agents.file_hash(database)
    manifest_path.write_bytes(agents.canonical_json_bytes(manifest))

    prefix = tmp_path / "curated-prefix"
    with pytest.raises(ValueError, match="labeled engineering campaign"):
        prepare_research_prefix(synthetic_research_bundle, prefix, end="2024-12-31")
    prepare_research_prefix(synthetic_research_bundle, prefix, end="2024-12-31", retrospective_smoke=True)
    before = load_existing_data(prefix)
    after = load_existing_data(synthetic_research_bundle)
    assert retrospective_universe(before) and retrospective_universe(after)
    journal_root = tmp_path / "historical-scripted"
    agents.CampaignJournal(journal_root, create_identity={
        "worker_kind": "scripted_worker",
        "retrospective_universe": retrospective_universe(before),
    })
    assert agents.campaign_report(journal_root)["evidence_scope"] == "retrospective_engineering"
    assert max(before["bars"]["date"]) == "2024-12-31"
    assert research_prefix_digest(before, "2024-12-31") == research_prefix_digest(after, "2024-12-31")


def test_openrouter_campaign_pins_route_and_retains_provider_usage(tmp_path, monkeypatch):
    import httpx
    from core.price_volume_model import budget_reservation, invoke_openrouter, load_model_approval

    approval_file = tmp_path / "approval.json"
    approval_file.write_text(json.dumps({
        "model": "openai/gpt-oss-120b", "provider": "openrouter", "endpoint": "deepinfra/bf16",
        "input_tokens_per_call": 131072, "output_tokens_per_call": 8192, "total_tokens": 3760128,
        "input_usd_per_million": "0.05", "output_usd_per_million": "0.25", "total_usd": "0.25",
        "seconds_per_call": 180, "total_worker_seconds": 4860,
    }), encoding="utf-8")
    approval = load_model_approval(approval_file)
    assert budget_reservation(approval, 26)["cost_upper_bound_usd"] == "0.0086016"
    route = {
        "tag": "deepinfra/bf16", "provider_name": "DeepInfra", "context_length": 131072,
        "max_completion_tokens": 117964, "pricing": {"prompt": "0.000000037", "completion": "0.00000017"},
        "supported_parameters": ["reasoning", "max_tokens", "response_format", "structured_outputs"],
    }
    messages = []

    def handler(request):
        if request.method == "GET":
            assert "Authorization" not in request.headers
            return httpx.Response(200, json={"data": {"id": approval["model"], "endpoints": [route]}})
        packet = json.loads(request.content)
        messages.append(packet)
        assert request.headers["authorization"] == "Bearer offline-test-key"
        return httpx.Response(200, json={
            "id": "gen-test", "model": approval["model"], "provider": "DeepInfra",
            "usage": {"prompt_tokens": 1800, "completion_tokens": 250, "cost": 0.0001091},
            "choices": [{"finish_reason": "stop", "message": {"content": '{"checked":true}'}}],
        })

    async_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: async_client(
        **kwargs, transport=httpx.MockTransport(handler),
    ))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER", "offline-test-key")
    assert agents._campaign_runtime(tmp_path, invoke_openrouter, {"approval": approval})["worker_kind"] == "openrouter"
    runtime = {"approval": approval, "reasoning_effort": "medium"}
    result = invoke_openrouter(agents.BASELINE_AGENT, {"phase": "research"}, runtime=runtime, worker_dir=tmp_path)
    assert result["response"] == {"checked": True}
    assert result["provider_cost_usd"] == "0.0001091"
    assert messages[0]["provider"] == {
        "only": ["deepinfra/bf16"], "allow_fallbacks": False, "require_parameters": True,
        "max_price": {"prompt": 0.05, "completion": 0.25, "request": 0},
    }
    assert messages[0]["tools"] == messages[0]["plugins"] == []
    assert messages[0]["max_tokens"] == 8192
    prediction_schema = messages[0]["response_format"]["json_schema"]["schema"]["properties"]["prediction"]
    assert prediction_schema["properties"]["prior_verdict"] == {"type": "null", "enum": [None]}
    from core.price_volume_model import _openrouter_route
    pinned = {**approval, "model_snapshot": "openai/gpt-oss-120b-20250101"}
    catalog = {"data": {"id": approval["model"], "endpoints": [route]}}
    route["name"] = "DeepInfra | openai/gpt-oss-120b-20250101"
    assert _openrouter_route(catalog, pinned) == "DeepInfra"
    route["name"] = "DeepInfra | openai/gpt-oss-120b-20250102"
    with pytest.raises(ValueError, match="pinned model snapshot"):
        _openrouter_route(catalog, pinned)
    route["context_length"] = 262144
    result = invoke_openrouter(agents.BASELINE_AGENT, {"phase": "research"}, runtime=runtime, worker_dir=tmp_path)
    assert result["status"] == "worker_failed"
    assert len(messages) == 1
