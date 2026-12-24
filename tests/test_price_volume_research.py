from __future__ import annotations

import hashlib
import math
import socket
import urllib.request
from datetime import date

import pytest

import core.price_volume_research as research
from core.backtest_fills import FrictionScenario
from core.price_volume_research import (
    BASE_COST_SCENARIO,
    STRESS_COST_SCENARIO,
    PolicySpec,
    aggregate_research_score,
    evaluate_policy,
    load_existing_data,
    research_utility,
)


def test_existing_bundle_load_is_read_only_and_never_reads_fundamentals(
    synthetic_research_bundle, monkeypatch
):
    database = synthetic_research_bundle / "pit_bundle.sqlite3"
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    original_connect = research.sqlite3.connect
    seen_connections: list[tuple[str, bool]] = []
    seen_statements: list[str] = []

    def tracked_connect(database_uri, *args, **kwargs):
        connection = original_connect(database_uri, *args, **kwargs)
        connection.set_trace_callback(seen_statements.append)
        connection.set_authorizer(
            lambda action, table, _column, _database, _trigger: (
                research.sqlite3.SQLITE_DENY
                if action == research.sqlite3.SQLITE_READ and table == "fundamentals"
                else research.sqlite3.SQLITE_OK
            )
        )
        seen_connections.append((str(database_uri), bool(kwargs.get("uri"))))
        return connection

    monkeypatch.setattr(research.sqlite3, "connect", tracked_connect)
    monkeypatch.setattr(socket, "create_connection", lambda *args, **kwargs: pytest.fail("network used"))
    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs: pytest.fail("network used"))

    data = load_existing_data(synthetic_research_bundle)

    after = hashlib.sha256(database.read_bytes()).hexdigest()
    assert after == before
    assert seen_connections
    assert all("mode=ro" in uri and uri_enabled for uri, uri_enabled in seen_connections)
    assert any("PRAGMA QUERY_ONLY=ON" in statement.upper() for statement in seen_statements)
    assert not any("FUNDAMENTALS" in statement.upper() for statement in seen_statements)
    assert "fundamentals" not in data


def test_loader_hashes_all_four_raw_inputs(synthetic_research_bundle):
    data = load_existing_data(synthetic_research_bundle)

    expected_names = {
        "pit_bundle.sqlite3",
        "bundle_manifest.json",
        "prices_provenance.json",
        "pit_price_identity_map.csv",
    }
    assert set(data["input_hashes"]) == expected_names
    for filename, digest in data["input_hashes"].items():
        assert digest == hashlib.sha256((synthetic_research_bundle / filename).read_bytes()).hexdigest()


def test_duplicate_price_keys_are_rejected(research_bundle_factory, tmp_path):
    bundle = research_bundle_factory(tmp_path / "duplicate", duplicate_price=True)

    with pytest.raises(ValueError, match="duplicate price"):
        load_existing_data(bundle)


def test_missing_database_digest_in_manifest_is_rejected(research_bundle_factory, tmp_path):
    bundle = research_bundle_factory(tmp_path / "missing-bundle-hash", missing_bundle_hash=True)

    with pytest.raises(ValueError, match="valid bundle_sha256"):
        load_existing_data(bundle)


def test_invalid_ohlcv_rows_are_flagged_and_retained(research_bundle_factory, tmp_path):
    bundle = research_bundle_factory(
        tmp_path / "invalid",
        start="2020-01-02",
        end="2020-01-03",
        invalid_bar=("AAA", "2020-01-02"),
    )

    data = load_existing_data(bundle)
    row = data["bars"].query("ticker == 'AAA' and date == '2020-01-02'").iloc[0]

    assert not row["bar_valid"]
    assert data["coverage_warnings"]["invalid_ohlcv_rows"] == 1


def test_zero_volume_rows_are_retained_for_eligibility_reset(research_bundle_factory, tmp_path):
    bundle = research_bundle_factory(
        tmp_path / "zero-volume",
        start="2020-01-02",
        end="2020-01-03",
        zero_volume=("AAA", "2020-01-02"),
    )

    data = load_existing_data(bundle)
    row = data["bars"].query("ticker == 'AAA' and date == '2020-01-02'").iloc[0]

    assert row["volume"] == 0
    assert row["bar_valid"]


def test_signal_uses_prior_bars_and_fills_at_the_next_open(price_volume_market_factory):
    data = price_volume_market_factory(
        sessions=230,
        close_overrides={("AAA", 199): 21.0},
        volume_overrides={("AAA", 199): 1_500.0},
        open_overrides={("AAA", 200): 30.0},
        high_overrides={("AAA", 200): 50.0},
    )

    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][202],
    )

    buys = [fill for fill in result["fills"] if fill["side"] == "BUY"]
    assert len(buys) == 1
    assert buys[0]["date"] == data["sessions"][200]
    assert buys[0]["reference_price"] == 30.0
    assert buys[0]["execution_price"] == pytest.approx(30.03)
    assert buys[0]["cash_delta"] == -20_000.0
    assert result["status"] == "complete"
    assert result["open_positions"][0]["ticker"] == "AAA"
    assert not [fill for fill in result["fills"] if fill["side"] == "SELL"]


def test_ema_cross_below_recent_high_buys_at_next_open(price_volume_market_factory):
    def simulate(policy, *, later_close=20., signal_volume=1_500., missing_bars=None):
        data = price_volume_market_factory(
            sessions=205, tickers=("AAA",),
            close_overrides={("AAA", 199): 21., ("AAA", 200): later_close},
            high_overrides={("AAA", 190): 23.},
            open_overrides={("AAA", 200): 30.},
            volume_overrides={("AAA", 199): signal_volume, ("AAA", 200): 4_000.},
            missing_bars=missing_bars,
        )
        result = evaluate_policy(data, policy, start=data["sessions"][200], end=data["sessions"][202])
        assert result["status"] == "complete"
        return [fill for fill in result["fills"] if fill["side"] == "BUY"]

    ema = PolicySpec(entry_rule="ema_cross")
    buys = simulate(ema)
    assert len(buys) == 1
    assert buys[0]["date"] == "2020-10-08"
    assert buys[0]["reference_price"] == 30.
    assert buys[0]["execution_price"] == pytest.approx(30.03)
    assert simulate(ema, later_close=22.) == buys
    assert not simulate(PolicySpec(), later_close=22.)
    assert not simulate(ema, later_close=22., signal_volume=1_000.)  # Still above the EMA on day 200.
    assert not simulate(ema, missing_bars={("AAA", 0)})  # The crossing lacks the full causal warmup.


def test_zero_volume_resets_the_full_200_session_eligibility_window(price_volume_market_factory):
    data = price_volume_market_factory(
        sessions=330,
        close_overrides={("AAA", 210): 21.0, ("AAA", 300): 22.0},
        volume_overrides={("AAA", 210): 1_500.0, ("AAA", 300): 1_500.0},
        zero_volume_bars={("AAA", 100)},
    )

    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][0],
        end=data["sessions"][305],
    )

    buys = [fill for fill in result["fills"] if fill["side"] == "BUY"]
    assert [fill["date"] for fill in buys] == [data["sessions"][301]]


def test_membership_is_as_of_signal_date_not_future_membership(price_volume_market_factory):
    data = price_volume_market_factory(
        sessions=250,
        close_overrides={("AAA", 210): 21.0},
        volume_overrides={("AAA", 210): 1_500.0},
        membership_events={"AAA": [(0, 1), (200, 0), (220, 1)], "BBB": [(0, 0)]},
    )

    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][0],
        end=data["sessions"][230],
    )

    assert not result["fills"]


def test_missing_held_symbol_bar_makes_full_panel_incomplete(price_volume_market_factory):
    data = price_volume_market_factory(
        sessions=230,
        close_overrides={("AAA", 199): 21.0},
        volume_overrides={("AAA", 199): 1_500.0},
        missing_bars={("AAA", 201)},
    )

    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][220],
    )

    assert result["status"] == "incomplete"
    assert result["incomplete_date"] == data["sessions"][201]
    assert result["metrics"] is None
    assert result["benchmark"] is None
    assert result["open_positions"][0]["ticker"] == "AAA"
    assert result["last_valuation_date"] == data["sessions"][200]


def test_held_identity_event_is_incomplete_without_rename_or_cash_settlement(
    price_volume_market_factory,
):
    data = price_volume_market_factory(
        sessions=230,
        close_overrides={("AAA", 199): 21.0},
        volume_overrides={("AAA", 199): 1_500.0},
    )
    data["identity_map"] = [
        {
            "canonical_ticker": "AAA",
            "provider_symbol": "AAA",
            "admitted_start": data["sessions"][0],
            "admitted_end": data["sessions"][200],
            "chain_id": "aaa",
            "continuity_kind": "same_issuer_rename",
            "warmup_predecessor": "",
        },
        {
            "canonical_ticker": "NEW",
            "provider_symbol": "NEW",
            "admitted_start": data["sessions"][201],
            "admitted_end": data["sessions"][-1],
            "chain_id": "aaa",
            "continuity_kind": "same_issuer_rename",
            "warmup_predecessor": "AAA",
        },
    ]

    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][220],
    )

    assert result["status"] == "incomplete"
    assert result["incomplete_date"] == data["sessions"][201]
    assert result["metrics"] is None
    assert result["open_positions"][0]["ticker"] == "AAA"
    assert not [fill for fill in result["fills"] if fill["side"] == "SELL"]


def test_return_63_ranking_precedes_alphabetical_tie_break(price_volume_market_factory):
    sessions = 230
    aaa = [20.0] * 137 + [20.0 + 5.0 * step / 62 for step in range(1, 63)] + [27.0]
    bbb = [40.0] * 137 + [40.0 + 8.0 * step / 62 for step in range(1, 63)] + [50.0]
    aaa.extend([27.0] * (sessions - len(aaa)))
    bbb.extend([50.0] * (sessions - len(bbb)))
    data = price_volume_market_factory(
        sessions=sessions,
        price_paths={"AAA": aaa, "BBB": bbb},
        volume_overrides={("AAA", 199): 1_500.0, ("BBB", 199): 1_500.0},
    )

    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][202],
    )

    buys = [fill["ticker"] for fill in result["fills"] if fill["side"] == "BUY"]
    assert buys == ["AAA", "BBB"]


def test_missing_selected_entry_does_not_promote_the_next_ranked_ticker(
    price_volume_market_factory,
):
    tickers = ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF")
    data = price_volume_market_factory(
        sessions=230,
        tickers=tickers,
        close_overrides={(ticker, 199): 41.0 for ticker in tickers},
        volume_overrides={(ticker, 199): 1_500.0 for ticker in tickers},
        missing_bars={("AAA", 200)},
    )

    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][201],
    )

    buys = [fill["ticker"] for fill in result["fills"] if fill["side"] == "BUY"]
    assert buys == ["BBB", "CCC", "DDD", "EEE"]
    assert result["skipped_entries"] == [
        {"date": data["sessions"][200], "ticker": "AAA", "reason": "missing_or_invalid_execution_open"}
    ]


def test_signal_at_final_close_does_not_execute_after_evaluation_end(price_volume_market_factory):
    data = price_volume_market_factory(
        sessions=230,
        close_overrides={("AAA", 202): 21.0},
        volume_overrides={("AAA", 202): 1_500.0},
    )

    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][202],
    )

    assert result["fills"] == []
    assert result["open_positions"] == []


def test_future_prefix_does_not_change_prior_receipts(price_volume_market_factory):
    data = price_volume_market_factory(
        sessions=230,
        close_overrides={("AAA", 199): 21.0},
        volume_overrides={("AAA", 199): 1_500.0},
    )
    future_changed = {**data, "bars": data["bars"].copy(deep=True)}
    future_mask = future_changed["bars"]["date"] > data["sessions"][210]
    future_changed["bars"].loc[future_mask & (future_changed["bars"]["ticker"] == "AAA"), "close"] = 1_000.0
    future_changed["bars"].loc[future_mask & (future_changed["bars"]["ticker"] == "AAA"), "high"] = 1_001.0

    original = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][210],
    )
    changed = evaluate_policy(
        future_changed,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][210],
    )

    assert original["fills"] == changed["fills"]
    assert original["daily_equity"] == changed["daily_equity"]


def test_complete_receipt_reports_exact_cagr_and_costed_spy_reference(
    price_volume_market_factory,
):
    data = price_volume_market_factory(sessions=230)
    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][202],
    )

    metrics = result["metrics"]
    elapsed_days = (
        date.fromisoformat(data["sessions"][202])
        - date.fromisoformat(data["sessions"][200])
    ).days
    expected_cagr = (metrics["final_equity"] / 100_000.0) ** (365.25 / elapsed_days) - 1.0
    assert metrics["cagr"] == pytest.approx(expected_cagr)
    assert result["benchmark"]["entry_date"] == data["sessions"][200]
    assert result["benchmark"]["entry_reference_price"] == pytest.approx(119.95)
    assert result["benchmark"]["friction_costs"]["spread_usd"] > 0
    assert result["benchmark"]["friction_costs"]["market_impact_usd"] > 0
    assert result["benchmark"]["turnover"] > 0


def test_zero_duration_reports_null_cagr(price_volume_market_factory):
    data = price_volume_market_factory(sessions=230)
    day = data["sessions"][200]

    result = evaluate_policy(data, PolicySpec(), start=day, end=day)

    assert result["status"] == "complete"
    assert result["metrics"]["cagr"] is None


def test_no_friction_round_trip_realizes_exact_trade_cash_pnl(price_volume_market_factory):
    data = price_volume_market_factory(
        sessions=230,
        close_overrides={("AAA", 199): 21.0, ("AAA", 201): 18.0},
        open_overrides={("AAA", 202): 18.0},
        volume_overrides={("AAA", 199): 1_500.0},
    )
    no_costs = FrictionScenario("none", 0, 0, 0)
    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][203],
        friction_scenario=no_costs,
    )

    buys = [fill for fill in result["fills"] if fill["side"] == "BUY"]
    sells = [fill for fill in result["fills"] if fill["side"] == "SELL"]
    assert len(buys) == len(sells) == 1
    assert buys[0]["date"] == data["sessions"][200]
    assert sells[0]["date"] == data["sessions"][202]
    assert buys[0]["gross_value"] == pytest.approx(20_000.0)
    assert sells[0]["reference_price"] == 18.0
    assert result["metrics"]["closed_trade_count"] == 1
    assert result["metrics"]["realized_pnl"] == pytest.approx(
        buys[0]["cash_delta"] + sells[0]["cash_delta"]
    )
    assert result["metrics"]["realized_pnl"] == pytest.approx(sells[0]["gross_value"] - 20_000)
    assert result["open_positions"] == []


def test_new_entry_notional_is_floored_from_previous_close_equity(price_volume_market_factory):
    data = price_volume_market_factory(
        sessions=230,
        close_overrides={
            ("AAA", 199): 21.0,
            ("AAA", 200): 21.12345,
            ("BBB", 200): 41.0,
        },
        volume_overrides={("AAA", 199): 1_500.0, ("BBB", 200): 1_500.0},
    )
    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][202],
    )

    buys = [fill for fill in result["fills"] if fill["side"] == "BUY"]
    assert [fill["ticker"] for fill in buys] == ["AAA", "BBB"]
    first_close_equity = result["daily_equity"][0]["equity"]
    second_entry_limit_cents = math.floor(first_close_equity * 0.20 * 100.0)
    second_entry_cost_cents = round(-buys[1]["cash_delta"] * 100)
    assert second_entry_cost_cents <= second_entry_limit_cents


def test_pending_identity_event_skips_new_old_identity_entry(price_volume_market_factory):
    data = price_volume_market_factory(
        sessions=230,
        close_overrides={("AAA", 199): 21.0},
        volume_overrides={("AAA", 199): 1_500.0},
        identity_map=[],
    )
    event_day = data["sessions"][200]
    data["identity_map"] = [
        {
            "canonical_ticker": "NEW",
            "provider_symbol": "NEW",
            "admitted_start": event_day,
            "admitted_end": "",
            "warmup_predecessor": "AAA",
        }
    ]

    result = evaluate_policy(
        data,
        PolicySpec(),
        start=data["sessions"][200],
        end=data["sessions"][201],
    )

    assert result["status"] == "complete"
    assert {item["reason"] for item in result["skipped_entries"]} >= {"identity_event"}
    assert not result["open_positions"]


def _utility_receipt(cagr: float, drawdown: float, trades: int = 1) -> dict:
    return {
        "status": "complete",
        "metrics": {
            "cagr": cagr,
            "max_drawdown": drawdown,
            "closed_trade_count": trades,
        },
    }


def test_research_utility_uses_worst_cost_gain_and_drawdown_guard():
    reference = {
        BASE_COST_SCENARIO.scenario_id: _utility_receipt(0.05, 0.20),
        STRESS_COST_SCENARIO.scenario_id: _utility_receipt(0.03, 0.21),
    }
    candidate = {
        BASE_COST_SCENARIO.scenario_id: _utility_receipt(0.08, 0.19),
        STRESS_COST_SCENARIO.scenario_id: _utility_receipt(0.055, 0.21),
    }

    result = research_utility(reference, candidate)

    assert result["comparable"]
    assert result["utility"] == pytest.approx(0.025)

    worse_drawdown = dict(candidate)
    worse_drawdown[STRESS_COST_SCENARIO.scenario_id] = _utility_receipt(0.055, 0.211)
    assert research_utility(reference, worse_drawdown)["utility"] == 0.0

    inactive = dict(candidate)
    inactive[BASE_COST_SCENARIO.scenario_id] = _utility_receipt(0.08, 0.19, trades=0)
    assert research_utility(reference, inactive)["utility"] == 0.0


def test_incomplete_utility_stays_null_and_score_always_uses_two_proposals():
    incomplete = {
        "status": "incomplete",
        "metrics": None,
    }
    reference = {
        BASE_COST_SCENARIO.scenario_id: _utility_receipt(0.05, 0.20),
        STRESS_COST_SCENARIO.scenario_id: _utility_receipt(0.03, 0.21),
    }
    candidate = {
        BASE_COST_SCENARIO.scenario_id: _utility_receipt(0.08, 0.19),
        STRESS_COST_SCENARIO.scenario_id: incomplete,
    }

    result = research_utility(reference, candidate)
    assert not result["comparable"]
    assert result["utility"] is None
    assert aggregate_research_score([result, {"comparable": True, "utility": 0.5}])["research_score"] is None
    assert aggregate_research_score(
        [{"comparable": True, "utility": 0.025}, {"comparable": True, "utility": 0.015}]
    )["research_score"] == pytest.approx(0.02)
    with pytest.raises(ValueError, match="exactly two"):
        aggregate_research_score([{"comparable": True, "utility": 0.025}])


def test_open_fill_cannot_use_final_daily_volume(price_volume_market_factory):
    data = price_volume_market_factory(
        sessions=230,
        tickers=("AAA",),
        close_overrides={("AAA", 199): 41.0},
        volume_overrides={("AAA", 199): 1_500.0},
    )
    start, end = data["sessions"][200], data["sessions"][201]
    normal = evaluate_policy(data, PolicySpec(), start=start, end=end)
    mask = (data["bars"]["date"] == start) & (data["bars"]["ticker"] == "AAA")
    data["bars"].loc[mask, "volume"] = 0
    suspicious = evaluate_policy(data, PolicySpec(), start=start, end=end)
    assert normal["fills"] and normal["fills"][0] == suspicious["fills"][0]
    assert suspicious["status"] == "incomplete"
    assert suspicious["incomplete_reason"] == "zero_volume_after_modeled_entry"
