from __future__ import annotations

import pytest

from core.price_volume_research import (
    BASE_COST_SCENARIO,
    STRESS_COST_SCENARIO,
    PolicyActivation,
    PolicySpec,
    evaluate_policy,
    evaluate_policy_schedule,
)


def _prefix(data, end):
    return {
        **data,
        "bars": data["bars"].loc[data["bars"]["date"] <= end].copy(),
        "membership": data["membership"].loc[data["membership"]["effective_date"] <= end].copy(),
        "sessions": tuple(day for day in data["sessions"] if day <= end),
        "metadata": {**data["metadata"], "data_cutoff": end},
    }


@pytest.fixture
def crossing_market(price_volume_market_factory):
    return price_volume_market_factory(
        sessions=232,
        close_overrides={("AAA", 192): 15, ("AAA", 199): 22, ("BBB", 200): 43, ("AAA", 201): 18},
        volume_overrides={("AAA", 199): 1800, ("BBB", 200): 1800},
    )


@pytest.mark.parametrize("scenario", [BASE_COST_SCENARIO, STRESS_COST_SCENARIO])
def test_schedule_retains_legacy_parity_and_commits_pending_intents(crossing_market, scenario):
    data = crossing_market
    sessions = data["sessions"]
    start, cut, end = sessions[200], sessions[200], sessions[211]
    p0 = PolicySpec()
    schedule = (PolicyActivation(start, p0),)
    intermediate = evaluate_policy_schedule(
        _prefix(data, cut), schedule, start=start, end=cut, boundary=True, friction_scenario=scenario,
    )
    legacy = evaluate_policy(data, p0, start=start, end=end, friction_scenario=scenario)
    continuous = evaluate_policy_schedule(
        _prefix(data, end), schedule, start=start, end=end, boundary=False, friction_scenario=scenario,
    )
    assert continuous.pop("continuity")["cash_cents"] == round(legacy["last_valuation"]["cash"] * 100)
    assert continuous == legacy
    assert [fill["ticker"] for fill in intermediate["fills"]] == ["AAA"]
    assert intermediate["open_positions"][0]["ticker"] == "AAA"
    assert intermediate["pending_intents"]["entries"][0]["intent_id"] == f"{cut}:BUY:BBB"
    assert intermediate["fills"] == continuous["fills"][:1]
    assert intermediate["daily_equity"] == continuous["daily_equity"][:1]


def test_switch_changes_only_next_close_actions_and_preserves_prior_pending_buy(crossing_market):
    data = crossing_market
    days = data["sessions"]
    start, cut, after, end = (days[i] for i in (200, 200, 201, 204))
    p0, chosen = PolicySpec(), PolicySpec(exit_sessions=5)
    initial = (PolicyActivation(start, p0),)
    signal = evaluate_policy_schedule(_prefix(data, cut), initial, start=start, end=cut, boundary=True)
    assert signal["pending_intents"]["entries"][0]["policy"] == p0.settings()

    continued = evaluate_policy_schedule(
        _prefix(data, after), (*initial, PolicyActivation(after, chosen)),
        start=start, end=after, boundary=True,
    )
    assert continued["fills"][1]["date"] == after
    assert continued["fills"][1]["ticker"] == "BBB"
    buy_intent = continued["continuity"]["fill_intents"][1]
    assert buy_intent["intent_id"] == signal["pending_intents"]["entries"][0]["intent_id"]
    assert buy_intent["policy"] == p0.settings()
    assert continued["pending_intents"]["exits"] == [{
        "intent_id": f"{after}:SELL:AAA", "ticker": "AAA", "side": "SELL", "signal_date": after,
        "policy": chosen.settings(), "reason": "prior_low_break",
    }]
    assert continued["open_positions"][0]["entry_cash_cost"] == signal["open_positions"][0]["entry_cash_cost"]

    final = evaluate_policy_schedule(
        _prefix(data, end), (*initial, PolicyActivation(after, chosen)),
        start=start, end=end, boundary=False,
    )
    sell = [row for row in final["fills"] if row["ticker"] == "AAA" and row["side"] == "SELL"]
    assert [row["date"] for row in sell] == [days[202]]
    assert final["continuity"]["fill_intents"][2]["policy"] == chosen.settings()
    assert final["continuity"]["cash_cents"] == 10_000_000 + sum(round(row["cash_delta"] * 100) for row in final["fills"])
    kept = evaluate_policy_schedule(_prefix(data, end), initial, start=start, end=end, boundary=False)
    assert not [row for row in kept["fills"] if row["ticker"] == "AAA" and row["side"] == "SELL"]


def test_first_close_abstention_preserves_warmup_order_at_open(crossing_market):
    start = crossing_market["sessions"][200]
    p0 = PolicySpec()
    data = _prefix(crossing_market, start)
    args = {"start": start, "end": start, "boundary": True, "opening_policy": p0}
    keep = evaluate_policy_schedule(data, (PolicyActivation(start, p0),), **args)
    abstain = evaluate_policy_schedule(data, (PolicyActivation(start, p0, allow_entries=False),), **args)
    assert [fill["ticker"] for fill in keep["fills"]] == ["AAA"]
    assert [order["ticker"] for order in keep["pending_intents"]["entries"]] == ["BBB"]
    assert abstain["fills"] == keep["fills"]
    assert abstain["continuity"]["fill_intents"] == keep["continuity"]["fill_intents"]
    assert abstain["pending_intents"]["entries"] == []


@pytest.fixture
def replay_fixture(price_volume_market_factory):
    from core import price_volume_agents as m1
    from core.price_volume_episodes import ResearcherArtifact
    from core.price_volume_research import research_prefix_digest
    from core.selection.continuous import Window, plan_replay

    data = price_volume_market_factory(
        sessions=251, tickers=("AAA", "BBB", "CCC"),
        close_overrides={("AAA", 192): 15, ("AAA", 199): 22, ("BBB", 200): 43, ("AAA", 201): 18,
                         ("CCC", 205): 43, ("AAA", 206): 16.5},
        volume_overrides={("AAA", 199): 1800, ("BBB", 200): 1800, ("CCC", 205): 1800},
    )
    sessions = data["sessions"]
    chunks = (sessions[200:206], *(sessions[i:i + 5] for i in range(206, 246, 5)))
    windows = tuple(Window(part, research_prefix_digest(_prefix(data, part[-1]), part[-1])) for part in chunks)
    warmup = sessions[:200]
    researcher = ResearcherArtifact.from_agent(m1.BASELINE_AGENT)
    plan = plan_replay(warmup, windows, researcher)
    return data, warmup, windows, researcher, plan


def _scripted(request):
    from core import price_volume_agents as m1

    turn = request["turn"]
    first_evidence, *_ = request["evidence_ids"]
    response = {
        "context_sha256": request["context_sha256"],
        "evidence_ids": [first_evidence],
        "prediction": {
            "rationale": "Check whether the shorter exit reduces peak to trough loss.",
            "metric": "max_drawdown", "direction": "decrease", "minimum_effect": 0.001, "prior_verdict": None,
        },
    }
    if request["phase"] == "continuous_probe":
        incumbent = request["incumbent_policy_hash"]
        if turn > 0:
            return {"status": "complete", "usage": {"input_tokens": 1, "output_tokens": 1},
                    "provider_cost_usd": "0", "response": {}}
        response.update(parent_policy_hash=incumbent, changes={"exit_sessions": 5})
    else:
        action = "ABSTAIN" if turn == 1 else "KEEP"
        policy_hash = None if action == "ABSTAIN" else request["incumbent_policy_hash"]
        if turn == 0:
            first = request["probes"][0]
            assert first["eligible"], first
            assert request["probes"][1]["status"] == "duplicate"
            action, policy_hash = "ADOPT", first["policy_hash"]
            response["evidence_ids"].append(first["evidence_id"])
        response.update(action=action, policy_hash=policy_hash)
        assert m1._worker_schema_for_request(request) == m1.CONTINUOUS_DECISION_SCHEMA
    return {
        "status": "complete", "usage": {"input_tokens": 1, "output_tokens": 1},
        "provider_cost_usd": "0", "response": response,
    }


def _runner(tmp_path, fixture, *, name="result"):
    from core.selection.continuous import run_replay

    data, warmup, windows, researcher, plan = fixture
    output = tmp_path / name
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)

    def run(*, worker=None, reveal=None, digest=None):
        return run_replay(
            output, warmup=warmup, windows=windows, researcher=researcher,
            approved_plan_sha256=digest or plan["plan_sha256"],
            reveal=reveal or (lambda end: _prefix(data, end)), scratch=scratch,
            fixture_worker=worker or (lambda agent, request, **_: _scripted(request)),
        )

    return output, run


def test_eight_decisions_continuous_and_replayed(tmp_path, replay_fixture):
    from core import price_volume_agents as m1

    data, _, windows, _, _ = replay_fixture
    output, run = _runner(tmp_path, replay_fixture)
    requested = []

    def reveal(end):
        if requested:
            assert len(m1.CampaignJournal(output).read("continuous_committed")) == len(requested)
        requested.append(end)
        return _prefix(data, end)

    def worker(agent, request, **kwargs):
        assert request["settled_account"]["end"] == requested[-1]
        # The next date and prefix pin cannot enter a worker packet.
        if len(requested) < len(windows):
            assert windows[len(requested)].sessions[0] not in str(request)
            assert windows[len(requested)].prefix_sha256 not in str(request)
        return _scripted(request)

    result = run(reveal=reveal, worker=worker)
    assert requested == [window.sessions[-1] for window in windows]
    assert len(result["settlements"]) == 9
    assert [row["choice"]["action"] for row in result["commitments"]] == ["ADOPT", "ABSTAIN", *["KEEP"] * 6]
    assert len(m1.CampaignJournal(output).read("dispatch_intent")) == 24
    assert len(m1.CampaignJournal(output).read("continuous_worker_receipt")) == 24
    journal = m1.CampaignJournal(output)
    assert journal.read("continuous_probe")[1]["payload"]["status"] == "duplicate"
    assert journal.read("continuous_probe")[2]["payload"]["status"] == "invalid"
    for scenario, account in result["account"].items():
        assert len(account["daily_equity"]) == sum(len(window.sessions) for window in windows)
        previous_close_buy = [order for order in account["continuity"]["fill_intents"] if order["ticker"] == "CCC"]
        assert previous_close_buy[0]["signal_date"] == windows[0].sessions[-1]
        assert previous_close_buy[0]["policy"] == PolicySpec().settings()
        assert account["continuity"]["cash_cents"] == 10_000_000 + sum(
            round(row["cash_delta"] * 100) for row in account["fills"]
        ), scenario
        assert account["last_valuation"]["equity"] == pytest.approx(
            account["last_valuation"]["cash"] + sum(p["market_value"] for p in account["open_positions"])
        )
    assert run(worker=lambda *a, **k: pytest.fail("unexpected replay dispatch")) == result
    assert len(journal.read("dispatch_intent")) == 24


@pytest.mark.parametrize("kind", ["continuous_settled", "continuous_committed"])
@pytest.mark.parametrize("before", [True, False])
def test_restart_at_settlement_or_commit(tmp_path, monkeypatch, replay_fixture, kind, before):
    from core import price_volume_agents as m1

    fixture = _two_windows(replay_fixture)
    output, run = _runner(tmp_path, fixture)
    original = m1.CampaignJournal.append
    stopped = False

    def crash(self, event_type, payload):
        nonlocal stopped
        interrupt = event_type == kind and not stopped
        if interrupt and before:
            stopped = True
            raise InterruptedError("before durable write")
        result = original(self, event_type, payload)
        if interrupt:
            stopped = True
            raise InterruptedError("after durable write")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(m1.CampaignJournal, "append", crash)
        with pytest.raises(InterruptedError):
            run()
    got = run()
    baseline, uninterrupted = _runner(tmp_path, fixture, name="uninterrupted")
    assert got == uninterrupted()
    assert m1.CampaignJournal(output).read() == m1.CampaignJournal(baseline).read()


def test_ambiguous_dispatch_never_retries(tmp_path, replay_fixture):
    from core import price_volume_agents as m1

    output, run = _runner(tmp_path, replay_fixture)

    def crash(*args, **kwargs):
        raise KeyboardInterrupt("post-intent")

    with pytest.raises(KeyboardInterrupt):
        run(worker=crash)
    with pytest.raises(m1.UncertainDispatch, match="never redispatch"):
        run(worker=lambda *a, **k: pytest.fail("ambiguous dispatch retried"))
    assert len(m1.CampaignJournal(output).read("dispatch_intent")) == 1


def test_blocks_forged_future_choice_and_does_not_reveal_next(tmp_path, replay_fixture):
    from core import price_volume_agents as m1

    data, _, windows, _, _ = replay_fixture
    _, run = _runner(tmp_path, replay_fixture)

    def worker(agent, request, **kwargs):
        result = _scripted(request)
        if request["phase"] == "continuous_commit":
            result["response"]["evidence_ids"].append("window:8:settled")
        return result

    def reveal(end):
        assert end == windows[0].sessions[-1]
        return _prefix(data, end)

    with pytest.raises(m1.CampaignBlocked, match="invalid continuous choice"):
        run(worker=worker, reveal=reveal)


def test_future_change_cannot_alter_committed_prefix(tmp_path, replay_fixture):
    from core import price_volume_agents as m1

    data, _, windows, _, _ = replay_fixture
    output, run = _runner(tmp_path, replay_fixture)
    requests = []

    def reveal(end):
        prefix = _prefix(data, end)
        if end != windows[0].sessions[-1]:
            prefix["bars"].loc[prefix["bars"]["date"] == end, "volume"] = 5.0
        return prefix

    def worker(agent, request, **kwargs):
        requests.append(request["context_sha256"])
        return _scripted(request)

    with pytest.raises(m1.CampaignBlocked, match="frozen prefix"):
        run(worker=worker, reveal=reveal)
    assert len(requests) == 3
    commits = m1.CampaignJournal(output).read("continuous_committed")
    assert len(commits) == 1
    result = run(worker=worker)
    assert commits[0]["payload"] == result["commitments"][0]
    assert len(requests) == 24


def test_blocks_extra_or_forged_settlement(tmp_path, replay_fixture):
    from core import price_volume_agents as m1

    output, run = _runner(tmp_path, replay_fixture)
    run()
    journal = m1.CampaignJournal(output)
    journal.append("continuous_settled", {"window": 9, "account_sha256": "0" * 64})
    with pytest.raises(m1.CampaignBlocked, match="extra event"):
        run(worker=lambda *a, **k: pytest.fail("unexpected dispatch"))


def _two_windows(fixture):
    from core.selection.continuous import plan_replay

    data, warmup, windows, researcher, _ = fixture
    return data, warmup, windows[:2], researcher, plan_replay(warmup, windows[:2], researcher)


@pytest.mark.parametrize("change", ["missing", "forged"])
def test_rejects_missing_or_forged_settled_evidence(tmp_path, replay_fixture, change):
    from core import price_volume_agents as m1

    fixture = _two_windows(replay_fixture)
    source, generate = _runner(tmp_path, fixture)
    output, replay = _runner(tmp_path, fixture, name="corrupt")
    generate()
    records = m1.CampaignJournal(source).read()
    corrupted = m1.CampaignJournal(output, create_identity=records[0]["payload"]["identity"])
    for row in records[1:]:
        if row["event_type"] == "continuous_settled":
            if change == "missing":
                continue
            row["payload"]["account_sha256"] = "1" * 64
        corrupted.append(row["event_type"], row["payload"])
    with pytest.raises(m1.CampaignBlocked, match="continuous_settled"):
        replay(worker=lambda *a, **k: pytest.fail("unverified journal dispatched"))


def test_valid_future_perturbation_only_changes_later_result(tmp_path, replay_fixture):
    from dataclasses import replace

    from core.price_volume_research import research_prefix_digest
    from core.selection.continuous import plan_replay

    data, warmup, windows, researcher, plan = _two_windows(replay_fixture)
    changed = _prefix(data, windows[-1].sessions[-1])
    rows = changed["bars"]["date"] == windows[-1].sessions[-1]
    changed["bars"].loc[rows, "volume"] *= 2
    windows_changed = (*windows[:-1], replace(
        windows[-1], prefix_sha256=research_prefix_digest(changed, windows[-1].sessions[-1]),
    ))
    _, left = _runner(tmp_path, (data, warmup, windows, researcher, plan))
    _, right = _runner(
        tmp_path, (changed, warmup, windows_changed, researcher, plan_replay(warmup, windows_changed, researcher)),
        name="changed-future",
    )
    old, new = left(), right()
    assert old["plan_sha256"] != new["plan_sha256"]
    assert old["commitments"] == new["commitments"]
    assert old["settlements"][0] == new["settlements"][0]
    assert old["settlements"][-1]["input_prefix_sha256"] != new["settlements"][-1]["input_prefix_sha256"]


def test_refuses_wrong_plan_or_exposed_future_rows(tmp_path, replay_fixture):
    from core import price_volume_agents as m1

    data, _, windows, _, _ = replay_fixture
    _, run = _runner(tmp_path, _two_windows(replay_fixture))
    with pytest.raises(m1.CampaignBlocked, match="approved digest"):
        run(digest="0" * 64, reveal=lambda cutoff: pytest.fail("reveal before plan verified"))

    def future(cutoff):
        return {**_prefix(data, cutoff), "bars": data["bars"]}

    with pytest.raises(m1.CampaignBlocked, match="future or unregistered rows"):
        run(reveal=future, worker=lambda *a, **k: pytest.fail("worker saw future rows"))
    assert windows[0].sessions[-1] < data["sessions"][-1]


def test_probe_after_abstention_compares_equal_entry_permission(tmp_path, price_volume_market_factory):
    from core import price_volume_agents as m1
    from core.price_volume_episodes import ResearcherArtifact
    from core.price_volume_research import research_prefix_digest
    from core.selection.continuous import Window, plan_replay

    # Entering the stock during the abstaining window would raise portfolio value.
    # The shorter exit is inert over this history, so it must not get that credit.
    data = price_volume_market_factory(
        sessions=215, tickers=("AAA",),
        close_overrides={("AAA", 206): 22, ("AAA", 207): 23, ("AAA", 208): 24, ("AAA", 209): 25},
        volume_overrides={("AAA", 206): 1800},
    )
    sessions = data["sessions"]
    windows = tuple(
        Window(part, research_prefix_digest(_prefix(data, part[-1]), part[-1]))
        for part in (sessions[200:205], sessions[205:210], sessions[210:215])
    )
    warmup = sessions[:200]
    researcher = ResearcherArtifact.from_agent(m1.BASELINE_AGENT)
    plan = plan_replay(warmup, windows, researcher)
    output, run = _runner(tmp_path, (data, warmup, windows, researcher, plan))

    def worker(_agent, request, **_kwargs):
        result = _scripted({**request, "turn": 2})
        if request["turn"] == 0 and request["phase"] == "continuous_commit":
            result["response"].update(action="ABSTAIN", policy_hash=None)
        if request["turn"] == 1 and request["phase"] == "continuous_probe" and request["probe_slot"] == 1:
            result["response"] = {
                "context_sha256": request["context_sha256"],
                "evidence_ids": request["evidence_ids"][:1],
                "parent_policy_hash": request["incumbent_policy_hash"],
                "changes": {"exit_sessions": 5},
                "prediction": {
                    "rationale": "A shorter exit should improve annualized return.",
                    "metric": "cagr", "direction": "increase", "minimum_effect": 0.001, "prior_verdict": None,
                },
            }
        return result

    result = run(worker=worker)
    assert result["commitments"][0]["choice"]["action"] == "ABSTAIN"
    measured = m1.CampaignJournal(output).find("continuous_probe", "evidence_id", "window:1:probe:1")[0]["payload"]
    assert measured["status"] == "measured"
    for scenario, candidate in measured["metrics"].items():
        assert result["settlements"][1]["portfolio"][scenario]["metrics"]["total_return"] == 0
        assert candidate["metrics"]["total_return"] > 0
    assert measured["hypothesis_outcome"] == {"verdict": "rejected", "signed_effects": {"base": 0.0, "stress": 0.0}}


def test_failed_result_is_not_a_reusable_worker_settlement(tmp_path, replay_fixture):
    from core import price_volume_agents as m1

    fixture = _two_windows(replay_fixture)
    source, run = _runner(tmp_path, fixture)
    original = run()
    assert run(worker=lambda *_a, **_k: pytest.fail("settled worker redispatched")) == original

    target, restore = _runner(tmp_path, fixture, name="failed")
    records = m1.CampaignJournal(source).read()
    journal = m1.CampaignJournal(target, create_identity=records[0]["payload"]["identity"])
    changed = False
    for row in records[1:]:
        event = row["event_type"]
        if event == "worker_settled" and not changed:
            event = "worker_failed"
            changed = True
        journal.append(event, row["payload"])
    assert changed
    with pytest.raises(m1.CampaignBlocked, match="worker failed"):
        restore(worker=lambda *_a, **_k: pytest.fail("failed worker redispatched"))


def test_worker_request_mutation_cannot_authorize_false_citation(tmp_path, replay_fixture):
    from core import price_volume_agents as m1

    fixture = _two_windows(replay_fixture)
    _, run = _runner(tmp_path, fixture)
    exposed = []

    def worker(_agent, request, **_kwargs):
        result = _scripted(request)
        if request["phase"] == "continuous_commit":
            false_id = "window:8:settled"
            request["evidence_ids"].append(false_id)
            result["response"]["evidence_ids"].append(false_id)
        return result

    def reveal(end):
        exposed.append(end)
        return _prefix(fixture[0], end)

    with pytest.raises(m1.CampaignBlocked, match="invalid continuous choice"):
        run(worker=worker, reveal=reveal)
    assert exposed == [fixture[2][0].sessions[-1]]


def test_reused_worker_response_cannot_change_committed_choice(tmp_path, replay_fixture):
    from core import price_volume_agents as m1
    from core.selection.continuous import plan_replay

    data, warmup, windows, researcher, _ = replay_fixture
    windows = windows[:3]
    fixture = data, warmup, windows, researcher, plan_replay(warmup, windows, researcher)
    output, run = _runner(tmp_path, fixture)
    template = {}

    def worker(_agent, request, **_kwargs):
        result = _scripted(request)
        template.clear()
        template.update(result["response"])
        return {**result, "response": template}

    result = run(worker=worker)
    commits = m1.CampaignJournal(output).read("continuous_committed")
    assert result["commitments"] == [event["payload"] for event in commits]
    assert [event["choice"]["action"] for event in result["commitments"]] == ["ADOPT", "ABSTAIN"]
    assert run(worker=lambda *_a, **_k: pytest.fail("settled response redispatched")) == result


def test_returned_metered_worker_failure_blocks_and_does_not_retry(tmp_path, replay_fixture):
    from core import price_volume_agents as m1

    fixture = _two_windows(replay_fixture)
    output, run = _runner(tmp_path, fixture)

    def worker(_agent, request, **_kwargs):
        if request["probe_slot"] == 1:
            return {**_scripted(request), "status": "worker_failed"}
        pytest.fail("explicit worker failure did not stop dispatch")

    with pytest.raises(m1.CampaignBlocked, match="worker failed.*no retry"):
        run(worker=worker)
    journal = m1.CampaignJournal(output)
    assert len(journal.read("dispatch_intent")) == 1
    assert journal.read("worker_settled")[0]["payload"]["result"]["status"] == "worker_failed"
    assert not journal.read("continuous_probe")
    with pytest.raises(m1.CampaignBlocked, match="worker failed.*no retry"):
        run(worker=lambda *_a, **_k: pytest.fail("failed worker redispatched"))
    assert len(journal.read("dispatch_intent")) == 1
