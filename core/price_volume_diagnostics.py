"""Read-only, deterministic diagnostics for price/volume evaluator receipts."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from math import floor, fsum, sqrt
from statistics import stdev
from typing import Any

from core.price_volume_agents import content_hash
from core.price_volume_research import ENTRY_HISTORY_SESSIONS, INITIAL_EQUITY_USD, _ema_crosses_up, _regime_metrics

DIAGNOSTIC_VERSION = 1
MIN_BUCKET_COUNT = 5
DELTA_METRICS = (
    "sharpe", "sortino", "profit_factor", "expectancy_usd", "closed_trades",
    "mean_holding_sessions", "max_drawdown", "mean_exposure", "turnover", "friction_usd",
)


def _distribution(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    if not ordered:
        return {"n": 0, "min": None, "p10": None, "median": None, "p90": None, "max": None}

    def percentile(fraction: float) -> float:
        rank = fraction * (len(ordered) - 1)
        lower = floor(rank)
        return ordered[lower] + (ordered[min(lower + 1, len(ordered) - 1)] - ordered[lower]) * (rank - lower)

    return {
        "n": len(ordered), "min": ordered[0], "p10": percentile(0.1),
        "median": percentile(0.5), "p90": percentile(0.9), "max": ordered[-1],
    }


def _observed_returns(equity: list[dict[str, Any]]) -> tuple[list[float], list[float]]:
    previous, peak = INITIAL_EQUITY_USD, INITIAL_EQUITY_USD
    returns, drawdowns = [], []
    for row in equity:
        mark = row["equity"]
        peak = max(peak, mark)
        returns.append(mark / previous - 1)
        drawdowns.append(1 - mark / peak)
        previous = mark
    return returns, drawdowns


def _signal_buckets(
    fills: list[dict[str, Any]], trades: list[dict[str, Any]] | None,
    receipt: dict[str, Any], data: dict[str, Any], positions: dict[str, int],
) -> dict[str, Any]:
    # The simulator places prior-close entries at the next open. Never read the
    # entry bar to reconstruct the signal, even for trades whose outcome is known.
    buys = [fill for fill in fills if fill["side"] == "BUY"]
    sessions = data["sessions"]
    lookback = receipt["policy"]["breakout_sessions"]
    ema_entry = receipt["policy"].get("entry_rule") == "ema_cross"
    history_lookback = ENTRY_HISTORY_SESSIONS - 1 if ema_entry else lookback
    wanted = set()
    windows = {}
    for fill in buys:
        key = fill["ticker"], fill["date"]
        index = positions[key[1]] - 1
        if index < history_lookback:
            continue
        days = sessions[index - history_lookback : index + 1]
        windows[key] = days
        wanted.update((key[0], day) for day in days)

    observed = {}
    if wanted:
        bars = data["bars"]
        tickers = {ticker for ticker, _ in wanted}
        dates = {day for _, day in wanted}
        for bar in bars.loc[
            bars["ticker"].isin(tickers) & bars["date"].between(min(dates), max(dates))
        ].itertuples(index=False):
            if (bar.ticker, bar.date) in wanted and bar.bar_valid and bar.volume > 0:
                observed[bar.ticker, bar.date] = bar

    thresholds = {"volume_ratio": (1.25, 1.5, 1.75, 2.0)}
    if not ema_entry:
        thresholds["breakout_margin"] = (0.01, 0.03, 0.05)
    counts = {name: [0] * (len(edges) + 1) for name, edges in thresholds.items()}
    outcomes = {name: [[] for _ in counts[name]] for name in thresholds}
    closed = {(trade["ticker"], trade["entry_date"]): trade["pnl"] for trade in trades or []}
    matched = 0
    for key, days in windows.items():
        bars = [observed.get((key[0], day)) for day in days]
        if any(bar is None for bar in bars):
            continue
        previous, signal = bars[-lookback - 1 : -1], bars[-1]
        mean_volume = sum(bar.volume for bar in previous) / lookback
        # Match the evaluator's multiplication order at the threshold boundary.
        if signal.volume < receipt["policy"]["volume_multiplier"] * mean_volume:
            continue
        values = {"volume_ratio": signal.volume / mean_volume}
        if ema_entry:
            if not _ema_crosses_up([bar.close for bar in bars], lookback):
                continue
        else:
            prior_high = max(bar.high for bar in previous)
            if signal.close <= prior_high:
                continue
            values["breakout_margin"] = signal.close / prior_high - 1
        matched += 1
        for name, value in values.items():
            bucket = bisect_right(thresholds[name], value)
            counts[name][bucket] += 1
            if key in closed:
                outcomes[name][bucket].append(closed[key])

    return {
        "scope": "Executed entries only. Closed-trade outcomes are conditional on selection and execution.",
        "executed_entries": len(buys),
        "matched": matched,
        "unmatched": len(buys) - matched,
        "closed_outcomes_available": trades is not None,
        "bucket_rule": "Left-inclusive at each edge. Sparse below 5 closed trades.",
        "features": {
            name: {
                "edges": list(edges),
                "buckets": [
                    {
                        "entries": count,
                        "closed_trades": len(pnl) if trades is not None else None,
                        "mean_closed_pnl_usd": fsum(pnl) / len(pnl) if pnl else None,
                        "sparse": len(pnl) < MIN_BUCKET_COUNT,
                    }
                    for count, pnl in zip(counts[name], outcomes[name], strict=True)
                ],
            }
            for name, edges in thresholds.items()
        },
    }


def project_receipt(receipt: dict[str, Any], *, receipt_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """Describe a completed or partial receipt without modifying its evaluator or data."""
    if receipt["input_hashes"] != data["input_hashes"]:
        raise ValueError("diagnostic data does not match the receipt's input hashes")

    sessions = data["sessions"]
    positions = {day: index for index, day in enumerate(sessions)}
    expected = positions[receipt["end"]] - positions[receipt["start"]] + 1
    equity = receipt["daily_equity"]
    complete = receipt["status"] == "complete" and len(equity) == expected
    metrics = receipt["metrics"] if complete else None
    trades = metrics["closed_trades"] if metrics is not None else None
    fills = receipt["fills"]
    pnl = [trade["pnl"] for trade in trades or []]
    winners = [amount for amount in pnl if amount > 0]
    losers = [amount for amount in pnl if amount < 0]
    holding = [positions[trade["exit_date"]] - positions[trade["entry_date"]] for trade in trades or []]
    returns, drawdowns = _observed_returns(equity)
    mean_daily = fsum(returns) / len(returns) if returns else None
    deviation = stdev(returns) if len(returns) >= 2 else 0.0
    downside = sqrt(fsum(min(value, 0.0) ** 2 for value in returns) / len(returns)) if returns else 0.0
    friction = {
        name: fsum(fill[key] for fill in fills)
        for name, key in (("spread", "spread_cost_usd"), ("impact", "market_impact_cost_usd"),
                          ("commission", "commission_usd"))
    }
    summary = {
        "sharpe": sqrt(252) * mean_daily / deviation if complete and deviation else None,
        "sortino": sqrt(252) * mean_daily / downside if complete and len(returns) >= 2 and downside else None,
        "profit_factor": fsum(winners) / -fsum(losers) if losers else None,
        "expectancy_usd": fsum(pnl) / len(pnl) if pnl else None,
        "average_win_usd": fsum(winners) / len(winners) if winners else None,
        "average_loss_usd": fsum(losers) / len(losers) if losers else None,
        "closed_trades": len(pnl) if trades is not None else None,
        "winning_trades": len(winners) if trades is not None else None,
        "losing_trades": len(losers) if trades is not None else None,
        "flat_trades": len(pnl) - len(winners) - len(losers) if trades is not None else None,
        "mean_holding_sessions": fsum(holding) / len(holding) if holding else None,
        "max_drawdown": max(drawdowns, default=None),
        "mean_exposure": fsum(row["exposure"] for row in equity) / len(equity) if equity else None,
        "turnover": fsum(fill["gross_value"] for fill in fills) / INITIAL_EQUITY_USD,
        "friction_usd": fsum(friction.values()),
    }
    undefined = {}
    for name, available, reason in (
        ("sharpe", summary["sharpe"], "zero_return_variation"),
        ("sortino", summary["sortino"], "no_downside_deviation"),
    ):
        if available is None:
            undefined[name] = (
                "partial_receipt" if not complete else "fewer_than_two_sessions" if len(returns) < 2 else reason
            )
    for name, reason in (
        ("profit_factor", "no_realized_losses"),
        ("expectancy_usd", "no_closed_trades"),
        ("average_win_usd", "no_winning_trades"),
        ("average_loss_usd", "no_losing_trades"),
        ("mean_holding_sessions", "no_closed_trades"),
    ):
        if summary[name] is None:
            undefined[name] = "partial_receipt" if trades is None else reason

    return {
        "version": DIAGNOSTIC_VERSION,
        "receipt_id": receipt_id,
        "receipt_sha256": content_hash(receipt),
        "input_sha256": content_hash(receipt["input_hashes"]),
        "scenario": receipt["scenario"]["scenario_id"],
        "panel": [receipt["start"], receipt["end"]],
        "coverage": {
            "complete": complete,
            "expected_sessions": expected,
            "observed_sessions": len(equity),
            "missing_sessions": expected - len(equity),
            "sparse_trade_sample": None if trades is None else len(pnl) < MIN_BUCKET_COUNT,
            "incomplete_date": receipt.get("incomplete_date"),
            "incomplete_reason": receipt.get("incomplete_reason"),
            "warnings": {
                key: len(value) if isinstance(value, list) else value
                for key, value in receipt.get("coverage_warnings", {}).items()
            },
        },
        "summary": summary,
        "undefined": undefined,
        "details": {
            "trade_pnl_usd": _distribution(pnl) if trades is not None else None,
            "holding_sessions": _distribution(holding) if trades is not None else None,
            "drawdown": _distribution(drawdowns),
            "exposure": _distribution([row["exposure"] for row in equity]),
            "friction_components_usd": friction,
            "open_positions": len(receipt["open_positions"]),
            "exit_counts": dict(Counter(trade["exit_reason"] for trade in trades)) if trades is not None else None,
            "skip_counts": dict(Counter(row["reason"] for row in receipt["skipped_entries"])),
            "prior_close_spy_regimes": _regime_metrics(equity),
            "signal_features": _signal_buckets(fills, trades, receipt, data, positions),
        },
    }


def diagnostic_delta(candidate: dict[str, Any], reference: dict[str, Any]) -> dict[str, Any]:
    if candidate["panel"] != reference["panel"] or candidate["input_sha256"] != reference["input_sha256"]:
        raise ValueError("diagnostic deltas require the same panel and data")

    comparable = candidate["coverage"]["complete"] and reference["coverage"]["complete"]
    current, previous = candidate["summary"], reference["summary"]
    return {
        "candidate_receipt_id": candidate["receipt_id"],
        "reference_receipt_id": reference["receipt_id"],
        "comparable": comparable,
        "candidate_minus_reference": {
            metric: current[metric] - previous[metric]
            if comparable and current[metric] is not None and previous[metric] is not None else None
            for metric in DELTA_METRICS
        },
    }
