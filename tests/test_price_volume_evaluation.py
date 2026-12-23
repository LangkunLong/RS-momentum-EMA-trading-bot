from copy import deepcopy

import pytest

from core.price_volume_agents import content_hash, policy_hash, policy_primitive
from core.price_volume_evaluation import M1_PAIRED, SCENARIOS
from core.price_volume_research import INITIAL_EQUITY_USD, PolicySpec, research_utility

P0 = PolicySpec()
CANDIDATE = PolicySpec(exit_sessions=5)
SCOPE = {
    "panel": {"start": "2021-01-04", "end": "2021-06-30", "sessions_sha256": "sessions"},
    "data": {"input_hashes": {"manifest": "development-data"}},
    "evaluator": {"initial_equity": INITIAL_EQUITY_USD, "source_hashes": {"simulator": "source"}},
}


def _bindings(policy, cagrs, drawdowns, activity=(1, 1)):
    result = {}
    for scenario, cagr, drawdown, closed in zip(SCENARIOS, cagrs, drawdowns, activity, strict=True):
        raw = {
            "status": "complete", "start": SCOPE["panel"]["start"], "end": SCOPE["panel"]["end"],
            "input_hashes": SCOPE["data"]["input_hashes"], "scenario": SCENARIOS[scenario],
            "policy": policy_primitive(policy),
            "metrics": {
                "initial_equity": INITIAL_EQUITY_USD, "cagr": cagr, "max_drawdown": drawdown,
                "closed_trade_count": closed,
            },
        }
        event = f"{policy_hash(policy)}:{scenario}"
        result[scenario] = {
            "receipt_id": event, "source_event_id": event, "result_sha256": content_hash(raw),
            "policy_hash": policy_hash(policy), "scope_sha256": content_hash(SCOPE), "result": raw,
        }
    return result


def _p0():
    return _bindings(P0, (.10, .08), (.20, .20))


def _score(candidate, *, p0=None, scope=SCOPE):
    return M1_PAIRED.evaluate(
        profile=M1_PAIRED.pin(), scope=scope, reference_policy=P0, candidate_policy=CANDIDATE,
        reference_receipts=_p0() if p0 is None else p0, candidate_receipts=candidate,
    )


@pytest.mark.parametrize(
    ("cagrs", "drawdowns", "activity", "status", "gain", "key"),
    [
        ((.12, .105), (.20, .19), (1, 1), "active_feasible", .02, [2, 0, .02]),
        ((.14, .075), (.20, .19), (1, 1), "active_feasible", -.005, [2, 0, -.005]),
        ((.20, .16), (.23, .22), (1, 1), "active_infeasible", .08, [1, -.03, .08]),
        ((.10, .08), (.20, .20), (1, 1), "active_feasible", 0, [2, 0, 0]),
        ((.20, .16), (.23, .22), (1, 0), "inactive", .08, [0, 0, 0]),
        ((.12, .11), (.20 + 1e-12, .19), (1, 1), "active_feasible", .02, [2, 0, .02]),
        ((.12, .11), (.19, .20 + 2e-12), (1, 1), "active_infeasible", .02, [1, -2e-12, .02]),
    ],
)
def test_m1_contract_examples(cagrs, drawdowns, activity, status, gain, key):
    reference, candidate = _p0(), _bindings(CANDIDATE, cagrs, drawdowns, activity)
    result = _score(candidate, p0=reference)
    legacy = research_utility(*({scenario: receipt["result"] for scenario, receipt in pair.items()}
                                for pair in (reference, candidate)))
    assert result["comparable"] and result["strategy_status"] == status
    assert result["signed_worst_cagr_gain"] == pytest.approx(gain)
    assert result["search_key"] == pytest.approx(key)
    assert result["legacy_m1_utility"] == legacy["utility"]
    assert result["guards"] == {
        "activity": legacy["activity_guard_passed"], "drawdown": legacy["drawdown_guard_passed"],
    }
    assert result["promotion_status"] == "not_evaluated"
    if status == "inactive":
        assert {"inactive_candidate", "excess_drawdown"} <= {item["code"] for item in result["reason_codes"]}


@pytest.mark.parametrize(
    ("corruption", "status", "reason"),
    [
        ("missing", "noncomparable", "missing_receipt"),
        ("incomplete", "noncomparable", "incomplete_receipt"),
        ("metric_absent", "noncomparable", "missing_metrics"),
        ("bad_digest", "invalid", "invalid_receipt_digest"),
        ("wrong_scenario", "invalid", "scenario_mismatch"),
        ("wrong_price", "invalid", "scenario_mismatch"),
        ("wrong_policy", "invalid", "policy_mismatch"),
        ("wrong_sources", "invalid", "measurement_scope_mismatch"),
        ("wrong_calendar", "invalid", "measurement_scope_mismatch"),
        ("wrong_data", "invalid", "measurement_scope_mismatch"),
        ("wrong_dates", "invalid", "measurement_scope_mismatch"),
        ("wrong_capital", "invalid", "invalid_receipt_metrics"),
        ("invalid_activity", "invalid", "invalid_receipt_metrics"),
        ("invalid_drawdown", "invalid", "invalid_receipt_metrics"),
        ("floating_nan", "invalid", "invalid_receipt_values"),
        ("contradictory_status", "invalid", "invalid_incomplete_receipt"),
        ("extra_scenario", "invalid", "unexpected_scenario_set"),
    ],
)
def test_receipt_boundary_preserves_partial_scenario_and_rejects_corruption(corruption, status, reason):
    candidate = _bindings(CANDIDATE, (.12, .105), (.20, .19))
    binding = candidate["stress"]
    raw = deepcopy(binding["result"])
    scope = deepcopy(SCOPE)
    if corruption == "missing":
        candidate.pop("stress")
    elif corruption in ("incomplete", "contradictory_status"):
        raw.update(status="incomplete", incomplete_date=raw["end"], incomplete_reason="missing_bar")
        if corruption == "incomplete":
            raw["metrics"] = None
    elif corruption == "metric_absent":
        del raw["metrics"]["cagr"]
    elif corruption == "wrong_scenario":
        raw["scenario"] = SCENARIOS["base"]
    elif corruption == "wrong_price":
        raw["scenario"]["market_impact_bps"] = 10
    elif corruption == "wrong_policy":
        raw["policy"]["exit_sessions"] = 20
    elif corruption == "wrong_sources":
        scope["evaluator"]["source_hashes"]["simulator"] = "other"
    elif corruption == "wrong_calendar":
        scope["panel"]["sessions_sha256"] = "other"
    elif corruption == "wrong_data":
        raw["input_hashes"]["manifest"] = "other"
    elif corruption == "wrong_dates":
        raw["start"] = "2021-02-01"
    elif corruption == "wrong_capital":
        raw["metrics"]["initial_equity"] = 1
    elif corruption == "invalid_activity":
        raw["metrics"]["closed_trade_count"] = True
    elif corruption == "invalid_drawdown":
        raw["metrics"]["max_drawdown"] = 1
    elif corruption == "floating_nan":
        raw["metrics"]["cagr"] = float("nan")
    elif corruption == "extra_scenario":
        candidate["second_stress"] = binding
    binding["result"] = raw
    if corruption == "bad_digest":
        binding["result_sha256"] = "wrong"
    elif corruption != "floating_nan":
        binding["result_sha256"] = content_hash(raw)

    result = _score(candidate, scope=scope)
    assert result["strategy_status"] == status and not result["comparable"]
    assert result["search_key"] is result["legacy_m1_utility"] is result["measured_gain_pass"] is None
    assert reason in {item["code"] for item in result["reason_codes"]}
    if corruption not in ("wrong_sources", "wrong_calendar", "extra_scenario"):
        assert result["scenario_results"]["base"]["comparable"]
        assert not result["scenario_results"]["stress"]["comparable"]


def test_exact_ties_and_optional_diagnostics():
    candidate = _bindings(CANDIDATE, (.10, .08), (.20, .20))
    result = _score(candidate)
    assert result["search_key"] == [2, 0, 0]
    assert result["scenario_results"]["base"]["candidate"]["diagnostics"]["path_reason"]
    result = _score(_bindings(CANDIDATE, (.50, .60), (.20, .20), (0, 1)))
    other = _score(_bindings(CANDIDATE, (.05, .02), (.01, .15), (1, 0)))
    assert result["search_key"] == other["search_key"] == [0, 0, 0]
