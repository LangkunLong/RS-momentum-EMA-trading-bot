from dataclasses import replace

import pytest

import core.price_volume_agents as m1
import core.price_volume_episodes as episodes
from core.price_volume_evaluation import EPISODE_DISCOVERY, M1_PAIRED, SCENARIOS
from core.price_volume_model import _openrouter_schema
from core.price_volume_research import PolicySpec
from scripts.price_volume_entry_demo import demonstrate as demonstrate_entry, scripted_worker as entry_worker
from scripts.price_volume_episode_demo import END, START, TARGET, demonstrate, prepare_fixture, scripted_worker


@pytest.fixture(scope="module")
def prefix(tmp_path_factory):
    return prepare_fixture(tmp_path_factory.mktemp("episode-market"))


def _run(output, prefix, *, mode="multi-step", slots=3, worker=scripted_worker, **profiles):
    return episodes.run_episode(
        output, data_root=prefix, spec=episodes.EpisodeSpec(START, END, mode, slots),
        worker=worker, researcher_id="fixture-script", **profiles,
    )


def test_known_answer_seeded_control_and_replay(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    result = demonstrate(first)
    assert result == demonstrate(first) == demonstrate(second)
    assert (first / "comparison.json").read_bytes() == (second / "comparison.json").read_bytes()
    fixed, chained = (result["arms"]["scripted"][mode] for mode in episodes.MODES)
    assert fixed["researcher_evaluation"]["best_eligible_m1_gain"] == 0
    assert chained["researcher_evaluation"]["best_eligible_m1_gain"] == pytest.approx(.012906, abs=1e-5)
    assert chained["researcher_evaluation"]["experiments_to_first_improvement"] == 2
    curve = chained["researcher_evaluation"]["best_so_far"]
    assert [point["best_observed_m1_gain"] for point in curve] == [
        0, chained["researcher_evaluation"]["best_eligible_m1_gain"], chained["researcher_evaluation"]["best_eligible_m1_gain"],
    ]
    assert result["one_edit_neighborhood"] == {"size": 11, "best_eligible_m1_gain": 0}
    assert sum(a != b for a, b in zip(
        m1.policy_primitive(TARGET).values(), m1.policy_primitive(PolicySpec()).values(), strict=True,
    )) == 2
    for arms in result["arms"].values():
        for arm in arms.values():
            assert arm["resources"]["offered_slots"] == 3 and arm["resources"]["executed_scenario_backtests"] == 8
            assert arm["provider_dispatch_intents"] == 0


def test_interruption_after_inference_and_one_scenario_resumes_only_unsettled_work(tmp_path, prefix, monkeypatch):
    counter = {"evaluations": [], "calls": []}
    evaluate = m1.evaluate_policy

    def worker(agent, request, **kwargs):
        counter["calls"].append(request["proposal_index"])
        return scripted_worker(agent, request, **kwargs)

    def interrupted(data, policy, *, start, end, friction_scenario):
        item = (m1.policy_hash(policy), friction_scenario.scenario_id)
        if policy == TARGET and friction_scenario.scenario_id == "stress" and item not in counter["evaluations"]:
            counter["evaluations"].append(item)
            raise KeyboardInterrupt
        counter["evaluations"].append(item)
        return evaluate(data, policy, start=start, end=end, friction_scenario=friction_scenario)

    monkeypatch.setattr(m1, "evaluate_policy", interrupted)
    first = _run(tmp_path, prefix, worker=worker)
    assert first["status"] == "interrupted"
    assert first["resources"]["model"]["dispatches"] == first["resources"]["model"]["settled"] == 2
    assert first["resources"]["executed_scenario_backtests"] == 5
    assert first["researcher_evaluation"]["best_eligible_m1_gain"] is None

    full = _run(tmp_path, prefix, worker=worker)
    assert full["status"] == "complete" and full["interruptions"] == first["interruptions"]
    assert full["resources"]["model"]["dispatches"] == 3
    assert full["resources"]["model"]["known_tokens"] == {"input_tokens": 3, "output_tokens": 3, "cached_input_tokens": 0}
    assert full["resources"]["model"]["known_cost_usd"] == "0"
    assert full["resources"]["model"]["unknown_latency_calls"] == 0
    assert full["resources"]["executed_scenario_backtests"] == 8
    assert counter["calls"] == [1, 2, 3]
    assert len(counter["evaluations"]) == 9
    assert counter["evaluations"].count((m1.policy_hash(TARGET), "base")) == 1
    assert counter["evaluations"].count((m1.policy_hash(TARGET), "stress")) == 2
    after = m1.file_hash(tmp_path / "report.json")
    assert _run(tmp_path, prefix, worker=worker) == full
    assert m1.file_hash(tmp_path / "report.json") == after
    assert len(counter["evaluations"]) == 9 and counter["calls"] == [1, 2, 3]

    journal = m1.CampaignJournal(tmp_path)
    events = journal.read()
    sequence = {(e["event_type"], e["payload"].get("event_id")): e["sequence"] for e in events}
    for record in full["experiments"]:
        experiment = record["experiment_id"]
        assert sequence["episode_experiment_intent", experiment] < sequence["policy_evaluated", f"{experiment}:base"]
        assert sequence["policy_evaluated", f"{experiment}:stress"] < sequence["episode_experiment", experiment]
        for role in ("candidate", "parent", "p0"):
            for link in record["receipt_links"][role].values():
                raw = journal.find("policy_evaluated", "event_id", link["source_event_id"])[0]["payload"]["result"]
                assert m1.content_hash(raw) == link["result_sha256"]

    branch = full["experiments"][1]
    for scenario, effect in branch["hypothesis_outcome"]["signed_effects"].items():
        assert effect == branch["parent_score"]["scenario_results"][scenario]["cagr_gain"]
    assert branch["parent_score"]["signed_worst_cagr_gain"] != branch["p0_score"]["signed_worst_cagr_gain"]


def test_invalid_and_duplicate_actions_do_not_run_or_gain_credit(tmp_path, prefix):
    earlier_context = None
    first_hash = m1.policy_hash(PolicySpec(volume_multiplier=1.75))

    def mixed(agent, request, **kwargs):
        nonlocal earlier_context
        slot = request["proposal_index"]
        parent, change = episodes.P0_HASH, {"volume_multiplier": 1.75}
        if slot == 3:
            parent, change = first_hash, {"exit_sessions": 5}
        if slot == 4:
            change = {"exit_sessions": 20, "breakout_sessions": 40}
        result = episodes.worker_response(request, parent, change, "Test a bounded change.")
        if slot == 1:
            earlier_context = request["context_sha256"]
        elif slot == 5:
            result["response"]["context_sha256"] = earlier_context
        elif slot == 6:
            result["response"]["parent_policy_hash"] = "forged-or-cross-task"
        return result

    report = _run(tmp_path, prefix, mode="fixed-p0", slots=6, worker=mixed)
    assert report["researcher_evaluation"]["proposal_counts"] == {
        "valid": 1, "duplicate": 1, "invalid": 4, "incomplete": 0,
    }
    records = report["experiments"]
    assert records[1]["actual_change"] is None and records[1]["receipt_links"]["previous_measurement"]
    assert "unavailable parent" in records[2]["reason"] and "unavailable parent" in records[5]["reason"]
    assert "exactly one" in records[3]["reason"]
    assert "context hash" in records[4]["reason"]
    assert report["resources"]["executed_scenario_backtests"] == 4
    assert report["researcher_evaluation"]["best_eligible_m1_gain"] == 0


def test_all_prior_parents_and_grounding_keep_measured_strategy_credit(tmp_path, prefix):
    requests = []

    def worker(agent, request, **kwargs):
        requests.append(request)
        result = scripted_worker(agent, request, **kwargs)
        response = result["response"]
        if request["proposal_index"] == 2:
            response["prediction"]["rationale"] = "Forecasting the effect of breakout_sessions=40."
            response["grounding"]["predicted_changes"] = {"breakout_sessions": 40}
        elif request["proposal_index"] == 3:
            response["parent_policy_hash"] = requests[1]["sequential_feedback"]["candidate_policy_hash"]
            response["grounding"]["predicted_parent_policy_hash"] = response["parent_policy_hash"]
            response["grounding"]["prior_tested_field"] = "breakout_sessions"
            response["prediction"]["rationale"] = "Testing exit_sessions=5 should avoid the reversal."
            response["grounding"]["predicted_changes"] = {"exit_sessions": 5}
        elif request["proposal_index"] == 4:
            response["grounding"]["prior_tested_field"] = "exit_sessions"
        return result

    report = _run(tmp_path, prefix, slots=4, worker=worker)
    first, branch, third, fourth = report["experiments"]
    assert third["parent_policy_hash"] == first["candidate_policy_hash"]
    assert branch["actual_change"]["field"] == "exit_sessions"
    assert branch["p0_score"]["measured_gain_pass"] is True
    assert branch["hypothesis_outcome"]["verdict"] == "supported"
    assert branch["grounding"] == {
        "flags": ["prediction_action_mismatch", "prose_mentions_other_setting"], "learning_evidence": "flagged_for_review",
    }
    assert third["actual_change"]["field"] == "breakout_sessions"
    assert third["p0_score"]["legacy_m1_utility"] is not None
    assert third["grounding"]["flags"] == [
        "prediction_action_mismatch", "prior_action_interpretation_mismatch", "prose_mentions_other_setting",
    ]
    assert fourth["grounding"]["flags"] == ["prior_action_interpretation_mismatch"]
    assert requests[2]["sequential_feedback"]["actual_change"]["field"] == "exit_sessions"
    assert requests[3]["sequential_feedback"]["actual_change"]["field"] == "breakout_sessions"
    assert "rationale" not in requests[2]["sequential_feedback"]["prediction"]
    assert "breakout_sessions=40" not in m1.canonical_json_bytes(requests[2]).decode()
    assert report["researcher_evaluation"]["best_eligible_m1_gain"] == branch["p0_score"]["legacy_m1_utility"]

    schema = _openrouter_schema(requests[2])
    assert "grounding" in schema["required"]
    assert schema["properties"]["parent_policy_hash"]["enum"] == requests[2]["allowed_parent_policy_hashes"]


def test_incomplete_measured_candidate_cannot_become_a_parent(tmp_path, prefix, monkeypatch):
    evaluate = m1.evaluate_policy
    first_policy = PolicySpec(volume_multiplier=1.75)

    def incomplete(data, policy, *, start, end, friction_scenario):
        result = evaluate(data, policy, start=start, end=end, friction_scenario=friction_scenario)
        if policy == first_policy and friction_scenario.scenario_id == "stress":
            result.update(status="incomplete", metrics=None, incomplete_date=end, incomplete_reason="test_missing_bars")
        return result

    def worker(agent, request, **kwargs):
        if request["proposal_index"] == 2:
            key = m1.policy_hash(first_policy)
            assert key not in request["allowed_parent_policy_hashes"]
            return episodes.worker_response(request, key, {"exit_sessions": 5}, "Attempt an incomplete parent.")
        return scripted_worker(agent, request, **kwargs)

    monkeypatch.setattr(m1, "evaluate_policy", incomplete)
    report = _run(tmp_path, prefix, worker=worker)
    first, second, third = report["experiments"]
    assert first["status"] == "incomplete"
    assert first["p0_score"]["scenario_results"]["base"]["comparable"]
    assert first["p0_score"]["legacy_m1_utility"] is None
    assert second["status"] == "invalid" and "unavailable parent" in second["reason"]
    assert third["status"] == "valid"
    assert not report["researcher_evaluation"]["comparable"]
    assert report["researcher_evaluation"]["best_eligible_m1_gain"] is None


@pytest.mark.parametrize("ambiguous", [True, False])
def test_unmetered_or_ambiguous_dispatch_halts_without_redispatch(tmp_path, prefix, ambiguous):
    calls = []

    def worker(agent, request, **kwargs):
        calls.append(request["proposal_index"])
        if ambiguous:
            raise KeyboardInterrupt
        return {"status": "timeout", "usage": None}

    for _ in range(2):
        report = _run(tmp_path, prefix, worker=worker)
        assert report["status"] == "interrupted"
        assert report["resources"]["model"]["dispatches"] == 1
        assert report["resources"]["model"]["unknown_token_calls"] == 1
        assert report["resources"]["model"]["unknown_cost_calls"] == 1
        assert report["researcher_evaluation"]["best_eligible_m1_gain"] is None
    assert calls == [1]


def test_profiles_are_pinned_on_resume_and_comparison(tmp_path, prefix):
    calls = []

    def fixture_strategy(**kwargs):
        calls.append(kwargs["profile"]["profile_sha256"])
        return M1_PAIRED.evaluate(**kwargs)

    regular = _run(tmp_path / "regular", prefix, slots=1)
    fixture_profile = replace(M1_PAIRED, profile_id="offline-dispatch-fixture", evaluate=fixture_strategy)
    alternate = _run(tmp_path / "fixture", prefix, slots=1, strategy_profile=fixture_profile)
    assert calls == [fixture_profile.pin()["profile_sha256"]] * 2
    assert regular["baseline"]["receipt_links"] == alternate["baseline"]["receipt_links"]
    assert regular["experiments"][0]["receipt_links"] == alternate["experiments"][0]["receipt_links"]

    changed = replace(fixture_profile, configuration_json='{"offline_fixture_change":true}')
    with pytest.raises(m1.CampaignBlocked, match="identity changed"):
        _run(tmp_path / "fixture", prefix, slots=1, strategy_profile=changed)
    with pytest.raises(m1.CampaignBlocked, match="identity changed"):
        _run(
            tmp_path / "fixture", prefix, slots=1, strategy_profile=fixture_profile,
            researcher_profile=replace(EPISODE_DISCOVERY, profile_id="changed"),
        )
    with pytest.raises(ValueError, match="matching evaluation profiles"):
        episodes.compare_episode_reports(regular, alternate)
    assert episodes.compare_episode_reports(regular, regular)["shadow_comparison"] == "tie"


def test_scoped_receipt_cache_reuses_scenarios_and_preserves_source_identity(tmp_path, prefix):
    data, scope = episodes._measurements(prefix, episodes.EpisodeSpec(START, END, "fixed-p0"))
    journal = m1.CampaignJournal(tmp_path, create_identity={})
    original = episodes._measure(journal, PolicySpec(), "baseline", data, scope)
    alias = episodes._measure(journal, PolicySpec(), "alias", data, scope)
    assert original["receipts"] == alias["receipts"]
    assert len(journal.read("policy_evaluated")) == len(journal.read("policy_evaluation_reused")) == 2
    for scenario in SCENARIOS:
        first, cached = (evaluation["bindings"][scenario] for evaluation in (original, alias))
        assert cached["source_event_id"] == first["receipt_id"] != cached["receipt_id"]
        assert cached["result_sha256"] == first["result_sha256"]


def test_paired_approval_is_matched_and_fails_before_transport(tmp_path, prefix, monkeypatch):
    approvals = {
        "provider": "openrouter", "model": "moonshotai/kimi-k3.1-pro", "endpoint": "kt/mxfp4",
        "model_snapshot": "moonshotai/kimi-k3.1-pro-20261023", "input_tokens_per_call": 1048576,
        "output_tokens_per_call": 2048, "total_tokens": 6303744, "input_usd_per_million": "0.35",
        "output_usd_per_million": "9.00", "total_usd": "2.313", "seconds_per_call": 90, "total_worker_seconds": 540,
    }
    spec = episodes.EpisodeSpec(START, END, "fixed-p0")
    with pytest.raises(m1.CampaignBlocked, match="historical development prefix"):
        episodes.plan_openrouter_pair(tmp_path, prefix, spec, approvals)

    data, scope = episodes._measurements(prefix, spec)
    scope["data"]["synthetic"] = False
    monkeypatch.setattr(episodes, "_measurements", lambda *_: (data, scope))
    plan = episodes.plan_openrouter_pair(tmp_path, prefix, spec, approvals)
    assert plan["dispatch_limit"] == 6
    assert plan["max_inference_usd"] == "2.3126016"
    assert set(plan["mode_order"]) == set(episodes.MODES)
    with pytest.raises(m1.CampaignBlocked, match="approved smoke plan"):
        episodes.run_openrouter_pair(tmp_path, prefix, spec, approvals, approved_plan_sha256="stale")
    with pytest.raises(m1.CampaignBlocked, match="budget"):
        episodes.plan_openrouter_pair(tmp_path, prefix, spec, approvals | {"total_worker_seconds": 539})

    def emulated_run(output, *, data_root, spec, **kwargs):
        assert kwargs["approved_plan"] == plan
        return {"status": "interrupted", "output": str(output), "mode": spec.mode}

    monkeypatch.setattr(episodes, "run_episode", emulated_run)
    report = episodes.run_openrouter_pair(tmp_path, prefix, spec, approvals, approved_plan_sha256=plan["plan_sha256"])
    assert report["status"] == "interrupted" and report["comparison"] is None
    assert list(report["arms"]) == plan["mode_order"][:1]


@pytest.mark.parametrize("alternative_entry", [False, True])
def test_paired_openrouter_smoke_uses_exact_route_and_resumes_without_network(
    tmp_path, prefix, monkeypatch, alternative_entry,
):
    import json

    import httpx

    model = "moonshotai/kimi-k3.1-pro"
    snapshot = f"{model}-20261023"
    endpoint = "kt/mxfp4"
    approval = {
        "provider": "openrouter", "model": model, "model_snapshot": snapshot, "endpoint": endpoint,
        "input_tokens_per_call": 1048576, "output_tokens_per_call": 2048, "total_tokens": 6303744,
        "input_usd_per_million": "0.35", "output_usd_per_million": "9.00", "total_usd": "2.313",
        "seconds_per_call": 90, "total_worker_seconds": 540,
    }
    spec = episodes.EpisodeSpec(START, END, "fixed-p0", 2 if alternative_entry else 3,
                                alternative_entry=alternative_entry)
    if not alternative_entry:
        data, scope = episodes._measurements(prefix, spec)
        scope["data"]["synthetic"] = False
        monkeypatch.setattr(episodes, "_measurements", lambda *_: (data, scope))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.delenv("OPENROUTER", raising=False)
    posts = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": {"id": model, "endpoints": [{
                "tag": endpoint, "name": f"KT | {snapshot}", "provider_name": "KT",
                "supported_parameters": ["max_tokens", "response_format", "structured_outputs", "reasoning"],
                "context_length": 1048576, "max_completion_tokens": 4096,
                "pricing": {"prompt": "0.00000030", "completion": "0.000008"},
            }]}})
        payload = json.loads(request.content)
        posts.append(payload)
        assert payload["provider"]["only"] == [endpoint]
        assert not payload["provider"]["allow_fallbacks"] and not payload["tools"] and not payload["plugins"]
        assert payload["max_tokens"] == 2048
        body = json.loads(payload["messages"][1]["content"])
        packet = body["request"]
        assert body["agent"] == m1.BASELINE_AGENT
        schema = payload["response_format"]["json_schema"]["schema"]
        assert "grounding" in schema["required"]
        assert schema["properties"]["parent_policy_hash"]["enum"] == packet["allowed_parent_policy_hashes"]
        if alternative_entry:
            assert packet["experiment_contract"] == m1.ENTRY_CONTRACT
            fields = schema["properties"]
            grounding = fields["grounding"]["properties"]
            assert fields["changes"]["anyOf"][-1]["properties"]["entry_rule"]["enum"] == ["breakout", "ema_cross"]
            assert grounding["predicted_changes"] == fields["changes"]
            assert "entry_rule" in grounding["prior_tested_field"]["enum"]
        worker = entry_worker if alternative_entry else scripted_worker
        response = worker(body["agent"], packet, runtime={}, worker_dir=tmp_path)["response"]
        return httpx.Response(200, json={
            "id": f"fixture-{len(posts)}", "model": snapshot, "provider": "KT",
            "usage": {"prompt_tokens": 800, "completion_tokens": 120, "cost": .0012},
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(response)}}],
        })

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(handler)))
    plan = episodes.plan_openrouter_pair(tmp_path, prefix, spec, approval)
    if alternative_entry:
        assert plan["experiment_contract"] == m1.ENTRY_CONTRACT
        assert plan["measurement_scope"]["data"]["synthetic"]
        assert plan["dispatch_limit"] == 4
        assert plan["max_inference_usd"] == "1.5417344"
        with pytest.raises(m1.CampaignBlocked, match="approved smoke plan"):
            episodes.run_openrouter_pair(tmp_path, prefix, spec, approval, approved_plan_sha256="unapproved")
        assert posts == []
    report = episodes.run_openrouter_pair(tmp_path, prefix, spec, approval, approved_plan_sha256=plan["plan_sha256"])
    assert report["status"] == "complete" and len(posts) == 2 * spec.slots
    if alternative_entry:
        for arm in report["arms"].values():
            assert arm["experiments"][0]["candidate_policy"]["entry_rule"] == "ema_cross"
            assert arm["experiments"][1]["declared_grounding"]["prior_tested_field"] == "entry_rule"
    else:
        assert report["comparison"]["m1_difference_right_minus_left"] > 0
    for arm in report["arms"].values():
        meter = arm["resources"]["model"]
        assert meter["provider_dispatch_intents"] == spec.slots
        assert float(meter["known_cost_usd"]) == pytest.approx(0.0012 * spec.slots)
        assert meter["known_tokens"]["input_tokens"] == 800 * spec.slots and meter["unknown_latency_calls"] == 0
    assert episodes.run_openrouter_pair(
        tmp_path, prefix, spec, approval, approved_plan_sha256=plan["plan_sha256"],
    ) == report
    assert len(posts) == 2 * spec.slots


def test_entry_demo_is_deterministic_and_replays_without_work(tmp_path, monkeypatch):
    first, replicate = tmp_path / "first", tmp_path / "replicate"
    report = demonstrate_entry(first)
    assert demonstrate_entry(replicate) == report
    assert (first / "episode/report.json").read_bytes() == (replicate / "episode/report.json").read_bytes()
    assert report["resources"]["executed_scenario_backtests"] == 6
    first_result, followup = report["experiments"]
    assert first_result["p0_score"]["signed_worst_cagr_gain"] == pytest.approx(-0.0375744)
    assert followup["parent_score"]["signed_worst_cagr_gain"] > 0
    assert followup["p0_score"]["signed_worst_cagr_gain"] == 0
    assert not first_result["grounding"]["flags"] and not followup["grounding"]["flags"]
    journal = m1.CampaignJournal(first / "episode")
    evidence = journal.find("diagnostic_packet", "event_id", "experiment:1")[0]["payload"]
    signal = evidence["scenarios"]["base"]["details"]["signal_features"]
    assert signal["matched"] == signal["executed_entries"] > 0
    assert set(signal["features"]) == {"volume_ratio"}

    def unexpected_work(*args, **kwargs):
        pytest.fail("settled entry experiment was rerun")

    monkeypatch.setattr(m1, "evaluate_policy", unexpected_work)
    spec = episodes.EpisodeSpec(START, END, "multi-step", 2, alternative_entry=True)
    kwargs = {
        "data_root": first / "development-prefix", "worker": unexpected_work,
        "researcher_id": "scripted-entry-182",
    }
    assert episodes.run_episode(first / "episode", spec=spec, **kwargs) == report
    with pytest.raises(m1.CampaignBlocked, match="episode identity changed"):
        episodes.run_episode(first / "episode", spec=replace(spec, alternative_entry=False), **kwargs)


def test_entry_edits_reject_noop_unknown_combined_and_seen_policies(tmp_path, prefix):
    ema = m1.policy_hash(PolicySpec(entry_rule="ema_cross"))
    edits = [
        (episodes.P0_HASH, {"entry_rule": "ema_cross"}),
        (episodes.P0_HASH, {"entry_rule": "breakout"}),
        (episodes.P0_HASH, {"entry_rule": "rsi"}),
        (episodes.P0_HASH, {"entry_rule": "ema_cross", "exit_sessions": 5}),
        (ema, {"entry_rule": "breakout"}),
    ]

    def worker(agent, request, **kwargs):
        parent, change = edits[request["proposal_index"] - 1]
        return episodes.worker_response(request, parent, change, "Test the entry grammar.")

    spec = episodes.EpisodeSpec(START, END, "multi-step", len(edits), alternative_entry=True)
    report = episodes.run_episode(tmp_path / "entry", data_root=prefix, spec=spec, worker=worker, researcher_id="entry-edits")
    assert [row["status"] for row in report["experiments"]] == ["valid", "invalid", "invalid", "invalid", "duplicate"]
    assert report["experiments"][-1]["candidate_policy_hash"] == episodes.P0_HASH
    assert report["resources"]["executed_scenario_backtests"] == 4
    legacy = _run(tmp_path / "legacy", prefix, slots=1, worker=worker)
    assert "outside the allowed strategy grammar" in legacy["experiments"][0]["reason"]
    assert legacy["resources"]["executed_scenario_backtests"] == 2
