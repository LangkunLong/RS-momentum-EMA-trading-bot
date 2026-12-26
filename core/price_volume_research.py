"""Fixed, existing-data price/volume research laboratory for M1."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import numpy as np

from core.backtest_fills import FrictionScenario, apply_friction


INPUT_FILES = (
    "pit_bundle.sqlite3",
    "bundle_manifest.json",
    "prices_provenance.json",
    "pit_price_identity_map.csv",
)
IDENTITY_COLUMNS = (
    "canonical_ticker",
    "provider_symbol",
    "identity_asof",
    "admitted_start",
    "admitted_end",
    "chain_id",
    "continuity_kind",
    "warmup_predecessor",
    "factor_anchor",
    "evidence_url",
)
_EXPOSED_METADATA_KEYS = {
    "bundle_kind",
    "universe_selection",
    "data_cutoff",
    "non_tradable_reference_symbols_json",
    "prices_provenance_sha256",
    "price_identity_map_sha256",
    "schema_version",
}


@dataclass(frozen=True)
class PolicySpec:
    """M1 settings and the entry rule offered by opt-in research episodes."""

    breakout_sessions: int = 20
    volume_multiplier: float = 1.5
    exit_sessions: int = 10
    entry_rule: str = "breakout"

    def __post_init__(self) -> None:
        if type(self.breakout_sessions) is not int or self.breakout_sessions not in {10, 20, 30, 40, 50, 60}:
            raise ValueError("breakout_sessions is outside the permitted strategy grammar")
        if (
            type(self.volume_multiplier) not in {int, float}
            or not math.isfinite(float(self.volume_multiplier))
            or float(self.volume_multiplier) not in {1.0, 1.25, 1.5, 1.75, 2.0}
        ):
            raise ValueError("volume_multiplier is outside the permitted strategy grammar")
        if type(self.exit_sessions) is not int or self.exit_sessions not in {5, 10, 20}:
            raise ValueError("exit_sessions is outside the permitted strategy grammar")
        if type(self.entry_rule) is not str or self.entry_rule not in ("breakout", "ema_cross"):
            raise ValueError("entry_rule is outside the permitted strategy grammar")

    def settings(self) -> dict[str, object]:
        values: dict[str, object] = {
            "breakout_sessions": self.breakout_sessions,
            "volume_multiplier": float(self.volume_multiplier),
            "exit_sessions": self.exit_sessions,
        }
        # Keep the original breakout receipt and policy hash representation.
        if self.entry_rule != "breakout":
            values["entry_rule"] = self.entry_rule
        return values


@dataclass(frozen=True)
class PolicyActivation:
    """At this session's close, use this strategy for all new signals."""

    session: str
    policy: PolicySpec
    allow_entries: bool = True

    def __post_init__(self) -> None:
        if (
            type(self.session) is not str or date.fromisoformat(self.session).isoformat() != self.session
            or not isinstance(self.policy, PolicySpec) or type(self.allow_entries) is not bool
        ):
            raise ValueError("invalid dated policy activation")


BASE_COST_SCENARIO = FrictionScenario("base", 5, 5, 0)
STRESS_COST_SCENARIO = FrictionScenario("stress", 12, 13, 0)
INITIAL_EQUITY_USD = 100_000.0
MAX_HOLDINGS = 5
POSITION_FRACTION = 0.20
DISCONTINUITY_RETURN_THRESHOLD = 0.50
ENTRY_HISTORY_SESSIONS = 200


def _as_date(value: object, field: str) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{field} must be an ISO date") from exc
    raise ValueError(f"{field} must be a date or ISO date string")


def _cash_cents(amount: float) -> int:
    return int(round(amount * 100))


def _cash_delta_cents(amount: float) -> int:
    return _cash_cents(amount)


def _is_member_at(
    ticker: str,
    day: str,
    events_by_ticker: dict[str, list[tuple[str, int]]],
) -> bool:
    current = False
    for effective_date, member in events_by_ticker.get(ticker, []):
        if effective_date > day:
            break
        current = bool(member)
    return current


def _identity_events(data: dict[str, Any], sessions: tuple[str, ...]) -> dict[str, set[str]]:
    session_set = set(sessions)
    cutoff_value = data.get("metadata", {}).get("data_cutoff")
    cutoff = str(cutoff_value or sessions[-1])
    result: dict[str, set[str]] = {}
    for row in data.get("identity_map", []):
        admitted_end = row.get("admitted_end")
        known_date = row.get("identity_asof") or ""
        if admitted_end and admitted_end < cutoff:
            event_index = next(
                (index for index, day in enumerate(sessions) if day > admitted_end and day >= known_date),
                None,
            )
            ticker = row.get("provider_symbol") or row.get("canonical_ticker")
            if event_index is not None and ticker:
                result.setdefault(sessions[event_index], set()).add(ticker)

        predecessor = (row.get("warmup_predecessor") or "").strip()
        admitted_start = row.get("admitted_start")
        if predecessor and admitted_start in session_set:
            effective = next((day for day in sessions if day >= max(admitted_start, known_date)), None)
            if effective is not None:
                result.setdefault(effective, set()).add(predecessor)
    return result


def _scenario_dict(scenario: FrictionScenario) -> dict[str, object]:
    return {
        "scenario_id": scenario.scenario_id,
        "half_spread_bps": scenario.half_spread_bps,
        "market_impact_bps": scenario.market_impact_bps,
        "commission_bps": scenario.commission_bps,
    }


def _ema_crosses_up(closes: list[float], span: int) -> bool:
    """Seed the EMA at the oldest close in the eligible 200-session window."""
    weight = 2 / (span + 1)
    prior_ema = closes[0]
    for close in closes[1:-1]:
        prior_ema += weight * (close - prior_ema)
    current_ema = prior_ema + weight * (closes[-1] - prior_ema)
    return closes[-2] <= prior_ema and closes[-1] > current_ema


def _signal_candidates(
    *,
    data: dict[str, Any],
    policy: PolicySpec,
    day_index: int,
    sessions: tuple[str, ...],
    rows_by_ticker: dict[str, dict[str, dict[str, Any]]],
    events_by_ticker: dict[str, list[tuple[str, int]]],
    held_tickers: set[str],
    regime_on: bool,
) -> list[dict[str, object]]:
    if not regime_on or day_index < ENTRY_HISTORY_SESSIONS - 1:
        return []
    day = sessions[day_index]
    non_tradable = set(data.get("metadata", {}).get("non_tradable_reference_symbols", ("IWM", "QQQ", "SPY")))
    candidates: list[dict[str, object]] = []
    for ticker, ticker_rows in rows_by_ticker.items():
        if ticker in non_tradable or ticker in held_tickers or not _is_member_at(ticker, day, events_by_ticker):
            continue
        current = ticker_rows.get(day)
        lookback_days = sessions[day_index - policy.breakout_sessions : day_index]
        lookback = [ticker_rows.get(session) for session in lookback_days]
        if current is None or any(row is None for row in lookback):
            continue
        if policy.entry_rule == "breakout" and current["close"] <= max(
            row["high"] for row in lookback if row is not None
        ):
            continue
        mean_volume = sum(row["volume"] for row in lookback if row is not None) / policy.breakout_sessions
        if current["volume"] < policy.volume_multiplier * mean_volume:
            continue
        eligible_days = sessions[day_index + 1 - ENTRY_HISTORY_SESSIONS : day_index + 1]
        history = [ticker_rows.get(session) for session in eligible_days]
        if any(row is None or not row["bar_valid"] or row["volume"] <= 0 for row in history):
            continue
        if policy.entry_rule == "ema_cross" and not _ema_crosses_up(
            [row["close"] for row in history], policy.breakout_sessions
        ):
            continue
        rank_reference = ticker_rows.get(sessions[day_index - 63])
        if rank_reference is None or rank_reference["close"] <= 0:
            continue
        return_63 = current["close"] / rank_reference["close"] - 1.0
        candidates.append({"ticker": ticker, "return_63": return_63, "signal_date": day})
    candidates.sort(key=lambda candidate: (-float(candidate["return_63"]), str(candidate["ticker"])))
    return candidates


def _metrics_for_result(
    *,
    initial_equity: float,
    final_equity: float,
    elapsed_days: int,
    daily_equity: list[dict[str, object]],
    closed_trades: list[dict[str, object]],
    open_positions: list[dict[str, object]],
    friction_costs: dict[str, float],
    turnover: float,
) -> dict[str, object]:
    equity_path = [initial_equity, *[float(item["equity"]) for item in daily_equity]]
    running_peak = initial_equity
    drawdowns = []
    for equity in equity_path:
        running_peak = max(running_peak, equity)
        drawdowns.append(0.0 if running_peak <= 0 else 1.0 - equity / running_peak)
    realized_pnl = sum(float(trade["pnl"]) for trade in closed_trades)
    unrealized_pnl = sum(float(position["unrealized_pnl"]) for position in open_positions)
    exposures = [float(item["exposure"]) for item in daily_equity]
    cagr = None if elapsed_days <= 0 else (final_equity / initial_equity) ** (365.25 / elapsed_days) - 1.0
    return {
        "initial_equity": initial_equity,
        "final_equity": final_equity,
        "total_return": final_equity / initial_equity - 1.0,
        "cagr": cagr,
        "max_drawdown": max(drawdowns),
        "closed_trade_count": len(closed_trades),
        "win_rate": (
            None
            if not closed_trades
            else sum(1 for trade in closed_trades if float(trade["pnl"]) > 0) / len(closed_trades)
        ),
        "realized_pnl": realized_pnl,
        "unrealized_pnl": unrealized_pnl,
        "mean_exposure": None if not exposures else sum(exposures) / len(exposures),
        "turnover": turnover / initial_equity,
        "friction_costs": friction_costs,
        "open_positions": open_positions,
        "closed_trades": closed_trades,
        "return_convention": "unrealized-inclusive price return",
    }


def _buy_hold_benchmark(
    *,
    spy_bars: dict[str, dict[str, Any]],
    panel_sessions: tuple[str, ...],
    scenario: FrictionScenario,
) -> dict[str, object]:
    """Buy SPY at the first panel open and mark the same shares at each close."""
    first_bar = spy_bars[panel_sessions[0]]
    final_bar = spy_bars[panel_sessions[-1]]
    cash_cents = _cash_cents(INITIAL_EQUITY_USD)
    target_cents = cash_cents
    while target_cents > 0:
        adverse_rate = (scenario.half_spread_bps + scenario.market_impact_bps) / 10_000.0
        quantity = (target_cents / 100.0) / (float(first_bar["open"]) * (1.0 + adverse_rate))
        fill = apply_friction(
            side="BUY",
            reference_price=float(first_bar["open"]),
            quantity=quantity,
            scenario=scenario,
        )
        buy_cost_cents = -_cash_delta_cents(fill.cash_delta)
        if 0 < buy_cost_cents <= cash_cents:
            break
        target_cents -= 1
    else:  # pragma: no cover - impossible for a positive valid SPY price
        raise ValueError("unable to size the SPY buy-and-hold reference")

    cash_cents -= buy_cost_cents
    daily_equity = []
    for day in panel_sessions:
        mark_value = quantity * float(spy_bars[day]["close"])
        equity = cash_cents / 100.0 + mark_value
        daily_equity.append({"date": day, "equity": equity, "invested_value": mark_value})
    final_equity = float(daily_equity[-1]["equity"])
    path = [INITIAL_EQUITY_USD, *[float(row["equity"]) for row in daily_equity]]
    peak = INITIAL_EQUITY_USD
    drawdown = 0.0
    for equity in path:
        peak = max(peak, equity)
        drawdown = max(drawdown, 0.0 if peak <= 0 else 1.0 - equity / peak)
    return {
        "initial_equity": INITIAL_EQUITY_USD,
        "final_equity": final_equity,
        "total_return": final_equity / INITIAL_EQUITY_USD - 1.0,
        "max_drawdown": drawdown,
        "mean_exposure": sum(
            float(row["invested_value"]) / float(row["equity"]) for row in daily_equity
        ) / len(daily_equity),
        "turnover": fill.gross_value / INITIAL_EQUITY_USD,
        "friction_costs": {
            "spread_usd": fill.spread_cost_usd,
            "market_impact_usd": fill.market_impact_cost_usd,
            "commission_usd": fill.commission_usd,
        },
        "quantity": quantity,
        "entry_date": panel_sessions[0],
        "entry_reference_price": float(first_bar["open"]),
        "final_close": float(final_bar["close"]),
        "return_convention": "unrealized-inclusive price return",
    }


def _has_open(bar: dict[str, Any] | None) -> bool:
    return bar is not None and math.isfinite(bar["open"]) and bar["open"] > 0


def _regime_metrics(daily_equity: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    groups = {key: [] for key in ("above_200dma", "at_or_below_200dma", "unavailable")}
    previous = INITIAL_EQUITY_USD
    for row in daily_equity:
        equity = float(row["equity"])
        groups[str(row["prior_close_spy_regime"])].append((equity / previous, float(row["exposure"])))
        previous = equity
    return {
        regime: {
            "sessions": len(days),
            "compounded_daily_return": math.prod(growth for growth, _ in days) - 1 if days else None,
            "mean_close_exposure": sum(exposure for _, exposure in days) / len(days) if days else None,
        }
        for regime, days in groups.items()
    }


def evaluate_policy(
    data: dict[str, Any],
    policy: PolicySpec,
    *,
    start: date | str,
    end: date | str,
    friction_scenario: FrictionScenario = BASE_COST_SCENARIO,
) -> dict[str, Any]:
    """Run the fixed causal strategy over one panel under one cost scenario."""
    return _evaluate_policy(data, policy, start=start, end=end, friction_scenario=friction_scenario)


def evaluate_policy_schedule(
    data: dict[str, Any],
    schedule: tuple[PolicyActivation, ...],
    *,
    start: str,
    end: str,
    boundary: bool,
    opening_policy: PolicySpec | None = None,
    friction_scenario: FrictionScenario = BASE_COST_SCENARIO,
) -> dict[str, Any]:
    """Replay one account from inception through the revealed close.

    An intermediate cutoff produces frozen next-open intents, not fills. The
    next activation cannot alter those intents, and first applies at its close.
    Initial warmup orders use the starting policy unless an opening policy
    preserves the same warmup intents for a first-window probe. A true terminal
    cutoff keeps the legacy no-final-signal convention.
    """
    if (
        not isinstance(schedule, tuple) or not schedule or type(boundary) is not bool
        or any(not isinstance(item, PolicyActivation) for item in schedule)
    ):
        raise ValueError("continuous evaluation requires a dated policy schedule and boundary flag")
    dates = tuple(item.session for item in schedule)
    sessions = tuple(data.get("sessions", ()))
    if (
        dates[0] != start or tuple(sorted(set(dates))) != dates
        or not sessions or sessions[-1] != end
        or not set(dates) <= set(sessions)
        or any(str(day) > end for day in sessions)
    ):
        raise ValueError("dated policies must be ordered within the revealed panel")
    bars, membership = data.get("bars"), data.get("membership")
    if (
        not isinstance(bars, pd.DataFrame) or not isinstance(membership, pd.DataFrame)
        or str(data.get("metadata", {}).get("data_cutoff")) != end
        or (bars["date"] > end).any() or (membership["effective_date"] > end).any()
        or any(
            (row.get(key) or "") > end for row in data.get("identity_map", ())
            for key in ("identity_asof", "admitted_start", "admitted_end")
        )
    ):
        raise ValueError("continuous evaluation accepts only the revealed observation prefix")
    return _evaluate_policy(
        data, opening_policy if opening_policy is not None else schedule[0].policy, start=start, end=end, friction_scenario=friction_scenario,
        schedule=schedule, boundary=boundary,
    )


def _evaluate_policy(
    data: dict[str, Any],
    policy: PolicySpec,
    *,
    start: date | str,
    end: date | str,
    friction_scenario: FrictionScenario,
    schedule: tuple[PolicyActivation, ...] = (),
    boundary: bool = False,
) -> dict[str, Any]:
    if not isinstance(policy, PolicySpec):
        raise ValueError("policy must be a PolicySpec")
    if not isinstance(friction_scenario, FrictionScenario):
        raise ValueError("friction_scenario must be a FrictionScenario")

    bars = data.get("bars")
    membership = data.get("membership")
    if not isinstance(bars, pd.DataFrame) or not isinstance(membership, pd.DataFrame):
        raise ValueError("research data must include price and membership frames")
    sessions = tuple(str(value) for value in data.get("sessions", ()))
    if not sessions:
        raise ValueError("research data must include SPY sessions")
    start_date = _as_date(start, "start").isoformat()
    end_date = _as_date(end, "end").isoformat()
    if end_date < start_date:
        raise ValueError("end must be on or after start")
    session_index = {day: index for index, day in enumerate(sessions)}
    if start_date not in session_index or end_date not in session_index:
        raise ValueError("both requested panel boundaries must be SPY sessions")
    first_index, final_index = session_index[start_date], session_index[end_date]
    panel_sessions = sessions[first_index : final_index + 1]
    panel_bars = bars.loc[bars["date"].between(start_date, end_date)]
    if not panel_sessions:
        raise ValueError("evaluation panel contains no SPY sessions")

    if bars.duplicated(["date", "ticker"]).any():
        raise ValueError("duplicate price key detected")
    rows_by_ticker: dict[str, dict[str, dict[str, Any]]] = {}
    for raw in bars.loc[bars["date"] <= end_date].to_dict(orient="records"):
        ticker = str(raw["ticker"])
        day = str(raw["date"])
        try:
            fields = {name: float(raw[name]) for name in ("open", "high", "low", "close", "volume")}
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("price frame has an invalid OHLCV schema") from exc
        structurally_valid = bool(raw.get("bar_valid", True)) and all(math.isfinite(value) for value in fields.values())
        structurally_valid = structurally_valid and all(fields[name] > 0 for name in ("open", "high", "low", "close"))
        structurally_valid = structurally_valid and fields["volume"] >= 0
        structurally_valid = structurally_valid and fields["high"] >= max(fields["open"], fields["low"], fields["close"])
        structurally_valid = structurally_valid and fields["low"] <= min(fields["open"], fields["high"], fields["close"])
        row = {**fields, "bar_valid": structurally_valid}
        rows_by_ticker.setdefault(ticker, {})[day] = row

    events_by_ticker: dict[str, list[tuple[str, int]]] = {}
    for row in membership.to_dict(orient="records"):
        ticker = str(row["ticker"])
        events_by_ticker.setdefault(ticker, []).append((str(row["effective_date"]), int(row["member"])))
    for values in events_by_ticker.values():
        values.sort()
    identity_events = _identity_events(data, sessions)

    spy_rows = rows_by_ticker.get("SPY", {})
    open_positions: dict[str, dict[str, Any]] = {}
    cash_cents = _cash_cents(INITIAL_EQUITY_USD)
    previous_close_equity = INITIAL_EQUITY_USD
    pending_exits: dict[str, str] = {}
    pending_entries: list[dict[str, object]] = []
    activations = {item.session: item for item in schedule}
    active = schedule[0] if schedule else None
    pending_signal_date: str | None = None
    pending_policy = policy
    fill_intents: list[dict[str, object]] = []
    prior_close_regime = "unavailable"
    first_signal_index = first_index - 1
    if first_signal_index >= 0:
        first_spy = spy_rows.get(sessions[first_signal_index])
        if first_spy is not None and first_spy["bar_valid"] and first_signal_index >= 199:
            spy_window = [spy_rows.get(day) for day in sessions[first_signal_index - 199 : first_signal_index + 1]]
            history_valid = all(row is not None and row["bar_valid"] for row in spy_window)
            regime = history_valid and (
                first_spy["close"] > sum(row["close"] for row in spy_window if row is not None) / 200
            )
            if history_valid:
                prior_close_regime = "above_200dma" if regime else "at_or_below_200dma"
            # The first scheduled decision is at the first session's close;
            # it cannot cancel an order generated during the prior close.
            if regime:
                pending_signal_date = sessions[first_signal_index]
                pending_entries = _signal_candidates(
                    data=data,
                    policy=policy,
                    day_index=first_signal_index,
                    sessions=sessions,
                    rows_by_ticker=rows_by_ticker,
                    events_by_ticker=events_by_ticker,
                    held_tickers=set(),
                    regime_on=True,
                )[:MAX_HOLDINGS]

    fills: list[dict[str, object]] = []
    daily_equity: list[dict[str, object]] = []
    closed_trades: list[dict[str, object]] = []
    skipped_entries: list[dict[str, object]] = []
    discontinuities: list[dict[str, object]] = []
    friction_costs = {"spread_usd": 0.0, "market_impact_usd": 0.0, "commission_usd": 0.0}
    turnover = 0.0
    last_valuation: dict[str, Any] = {
        "date": None,
        "equity": INITIAL_EQUITY_USD,
        "cash": INITIAL_EQUITY_USD,
        "positions": [],
    }

    def position_snapshot() -> list[dict[str, object]]:
        result = []
        for ticker, position in sorted(open_positions.items()):
            mark = float(position["last_mark"])
            market_value = float(position["quantity"]) * mark
            result.append(
                {
                    "ticker": ticker,
                    "quantity": float(position["quantity"]),
                    "entry_date": str(position["entry_date"]),
                    "entry_cash_cost": int(position["entry_cash_cost_cents"]) / 100.0,
                    "last_mark": mark,
                    "market_value": market_value,
                    "unrealized_pnl": market_value - int(position["entry_cash_cost_cents"]) / 100.0,
                }
            )
        return result

    def result_base() -> dict[str, Any]:
        return {
            "policy": policy.settings(),
            "scenario": _scenario_dict(friction_scenario),
            "start": start_date,
            "end": end_date,
            "fills": fills,
            "daily_equity": daily_equity,
            "skipped_entries": skipped_entries,
            "benchmark": None,
            "coverage_warnings": {
                "invalid_ohlcv_rows": int((~panel_bars["bar_valid"]).sum()) if "bar_valid" in panel_bars else None,
                "zero_volume_rows": int((panel_bars["volume"] == 0).sum()),
                "post_entry_discontinuities": discontinuities,
            },
            "input_hashes": dict(data.get("input_hashes", {})),
        }

    def intent(ticker: str, side: str) -> dict[str, object]:
        return {
            "intent_id": f"{pending_signal_date}:{side}:{ticker}",
            "ticker": ticker,
            "side": side,
            "signal_date": pending_signal_date,
            "policy": pending_policy.settings(),
        }

    def continuity() -> dict[str, Any]:
        return {
            "active_policy": active.policy.settings(),
            "allow_entries": active.allow_entries,
            "cash_cents": cash_cents,
            "previous_close_equity": previous_close_equity,
            "prior_close_spy_regime": prior_close_regime,
            "fill_intents": fill_intents,
            "friction_costs": dict(friction_costs),
            "gross_turnover": turnover,
            "pending_intents": {
                "exits": [{**intent(ticker, "SELL"), "reason": reason} for ticker, reason in sorted(pending_exits.items())],
                "entries": [{**intent(str(entry["ticker"]), "BUY"), **entry} for entry in pending_entries],
            },
        }

    def incomplete(
        day: str,
        reason: str,
        observation: dict[str, object],
    ) -> dict[str, Any]:
        base = result_base()
        base.update(
            {
                "status": "incomplete",
                "incomplete_date": day,
                "incomplete_reason": reason,
                "missing_observation": observation,
                "metrics": None,
                "last_valuation_date": last_valuation["date"],
                "last_valuation": last_valuation,
                "open_positions": position_snapshot(),
                "pending_intents": {
                    "exits": [{"ticker": ticker, "reason": why} for ticker, why in sorted(pending_exits.items())],
                    "entries": list(pending_entries),
                },
            }
        )
        if schedule:
            base["continuity"] = continuity()
        return base

    def record_fill(ticker: str, day: str, fill: Any) -> None:
        nonlocal turnover
        fills.append(
            {
                "date": day,
                "ticker": ticker,
                "side": fill.side,
                "reference_price": fill.reference_price,
                "execution_price": fill.execution_price,
                "quantity": fill.quantity,
                "gross_value": fill.gross_value,
                "cash_delta": fill.cash_delta,
                "spread_cost_usd": fill.spread_cost_usd,
                "market_impact_cost_usd": fill.market_impact_cost_usd,
                "commission_usd": fill.commission_usd,
            }
        )
        if schedule:
            fill_intents.append(intent(ticker, fill.side))
        turnover += fill.gross_value
        friction_costs["spread_usd"] += fill.spread_cost_usd
        friction_costs["market_impact_usd"] += fill.market_impact_cost_usd
        friction_costs["commission_usd"] += fill.commission_usd

    for day_index in range(first_index, final_index + 1):
        day = sessions[day_index]
        spy_bar = spy_rows.get(day)
        # At the open, only the open price and effective identity are observable.
        for ticker in sorted(open_positions):
            if ticker in identity_events.get(day, set()):
                return incomplete(
                    day,
                    "held_identity_event",
                    {"kind": "identity_event", "ticker": ticker, "date": day},
                )
            held_bar = rows_by_ticker.get(ticker, {}).get(day)
            if not _has_open(held_bar):
                return incomplete(
                    day,
                    "missing_or_invalid_held_symbol_bar",
                    {"kind": "held_symbol_bar", "ticker": ticker, "date": day},
                )

        exited_today: set[str] = set()
        zero_volume_exits = []
        for ticker, reason in list(pending_exits.items()):
            position = open_positions.get(ticker)
            if position is None:
                continue
            bar = rows_by_ticker[ticker][day]
            fill = apply_friction(
                side="SELL",
                reference_price=bar["open"],
                quantity=float(position["quantity"]),
                scenario=friction_scenario,
            )
            if bar["volume"] == 0:
                zero_volume_exits.append(ticker)
            delta_cents = _cash_delta_cents(fill.cash_delta)
            cash_cents += delta_cents
            record_fill(ticker, day, fill)
            trade_pnl = (int(position["buy_cash_delta_cents"]) + delta_cents) / 100.0
            closed_trades.append(
                {
                    "ticker": ticker,
                    "entry_date": position["entry_date"],
                    "exit_date": day,
                    "exit_reason": reason,
                    "pnl": trade_pnl,
                }
            )
            exited_today.add(ticker)
            del open_positions[ticker]
        pending_exits.clear()

        for candidate in pending_entries:
            ticker = str(candidate["ticker"])
            why: str | None = None
            bar = rows_by_ticker.get(ticker, {}).get(day)
            if ticker in identity_events.get(day, set()):
                why = "identity_event"
            elif ticker in exited_today:
                why = "exited_at_same_open"
            elif ticker in open_positions:
                why = "already_held"
            elif not _is_member_at(ticker, day, events_by_ticker):
                why = "not_member_at_execution"
            elif not _has_open(bar):
                why = "missing_or_invalid_execution_open"
            elif len(open_positions) >= MAX_HOLDINGS:
                why = "position_limit"
            elif cash_cents <= 0:
                why = "no_cash"
            if why is not None:
                skipped_entries.append({"date": day, "ticker": ticker, "reason": why})
                continue

            target_cents = min(
                max(0, int(math.floor(previous_close_equity * POSITION_FRACTION * 100.0))),
                cash_cents,
            )
            while target_cents > 0:
                total_rate = (friction_scenario.half_spread_bps + friction_scenario.market_impact_bps) / 10_000.0
                adverse_price = float(bar["open"]) * (1.0 + total_rate)
                quantity = (target_cents / 100.0) / adverse_price
                fill = apply_friction(
                    side="BUY",
                    reference_price=bar["open"],
                    quantity=quantity,
                    scenario=friction_scenario,
                )
                buy_cost_cents = -_cash_delta_cents(fill.cash_delta)
                if 0 < buy_cost_cents <= cash_cents:
                    break
                target_cents -= 1
            else:
                skipped_entries.append({"date": day, "ticker": ticker, "reason": "no_cash"})
                continue

            cash_cents -= buy_cost_cents
            record_fill(ticker, day, fill)
            open_positions[ticker] = {
                "quantity": fill.quantity,
                "entry_date": day,
                "entry_cash_cost_cents": buy_cost_cents,
                "buy_cash_delta_cents": -buy_cost_cents,
                "last_mark": float(bar["open"]),
            }

        pending_entries = []
        if zero_volume_exits:
            return incomplete(
                day, "zero_volume_on_modeled_exit",
                {"kind": "execution_bar_volume", "ticker": zero_volume_exits[0], "date": day},
            )
        if spy_bar is None or not spy_bar["bar_valid"]:
            return incomplete(day, "missing_or_invalid_spy_bar", {"kind": "spy_bar", "date": day})
        for ticker in sorted(open_positions):
            if not rows_by_ticker[ticker][day]["bar_valid"]:
                return incomplete(
                    day, "missing_or_invalid_held_symbol_bar",
                    {"kind": "held_symbol_bar", "ticker": ticker, "date": day},
                )
        invested_value = 0.0
        for ticker, position in open_positions.items():
            bar = rows_by_ticker[ticker][day]
            if bar["volume"] <= 0 and position["entry_date"] == day:
                return incomplete(
                    day, "zero_volume_after_modeled_entry",
                    {"kind": "execution_bar_volume", "ticker": ticker, "date": day},
                )
            previous_mark = float(position["last_mark"])
            close_value = float(bar["close"])
            day_return = close_value / previous_mark - 1.0 if previous_mark > 0 else 0.0
            if day != position["entry_date"] and abs(day_return) >= DISCONTINUITY_RETURN_THRESHOLD:
                discontinuities.append(
                    {"date": day, "ticker": ticker, "close_return": day_return, "threshold": DISCONTINUITY_RETURN_THRESHOLD}
                )
            position["last_mark"] = close_value
            invested_value += float(position["quantity"]) * close_value

        cash = cash_cents / 100.0
        equity = cash + invested_value
        if not math.isfinite(equity) or equity <= 0:
            return incomplete(day, "invalid_equity", {"kind": "portfolio_equity", "date": day})
        exposure = invested_value / equity
        daily_equity.append(
            {
                "date": day, "equity": equity, "invested_value": invested_value, "exposure": exposure,
                "prior_close_spy_regime": prior_close_regime,
            }
        )
        last_valuation = {
            "date": day,
            "equity": equity,
            "cash": cash,
            "positions": position_snapshot(),
        }
        previous_close_equity = equity

        # A new policy can govern this close, never the open just processed.
        if day in activations:
            active = activations[day]
        if day_index == final_index and not boundary:
            continue
        close_policy = active.policy if active is not None else policy
        pending_signal_date, pending_policy = day, close_policy
        regime_days = sessions[max(0, day_index - 199) : day_index + 1]
        if len(regime_days) < 200:
            regime_on = False
            prior_close_regime = "unavailable"
        else:
            regime_bars = [spy_rows.get(session) for session in regime_days]
            if any(bar is None or not bar["bar_valid"] for bar in regime_bars):
                return incomplete(day, "missing_or_invalid_spy_lookback", {"kind": "spy_lookback", "date": day})
            regime_on = spy_bar["close"] > sum(bar["close"] for bar in regime_bars if bar is not None) / 200
            prior_close_regime = "above_200dma" if regime_on else "at_or_below_200dma"

        for ticker in sorted(open_positions):
            ticker_rows = rows_by_ticker[ticker]
            if not _is_member_at(ticker, day, events_by_ticker):
                pending_exits[ticker] = "membership_removed"
                continue
            if not regime_on:
                pending_exits[ticker] = "market_regime_off"
                continue
            if day_index >= close_policy.exit_sessions:
                prior_lows = [
                    ticker_rows.get(session)
                    for session in sessions[day_index - close_policy.exit_sessions : day_index]
                ]
                if all(row is not None and row["bar_valid"] for row in prior_lows):
                    if ticker_rows[day]["close"] < min(row["low"] for row in prior_lows if row is not None):
                        pending_exits[ticker] = "prior_low_break"

        # Freeze only the slots available at this close. If a selected entry
        # cannot execute at the next open, do not promote a lower-ranked name.
        entry_slots = max(0, min(MAX_HOLDINGS, MAX_HOLDINGS - len(open_positions) + len(pending_exits)))
        pending_entries = _signal_candidates(
            data=data,
            policy=close_policy,
            day_index=day_index,
            sessions=sessions,
            rows_by_ticker=rows_by_ticker,
            events_by_ticker=events_by_ticker,
            held_tickers=set(open_positions),
            regime_on=regime_on,
        )[:entry_slots] if active is None or active.allow_entries else []

    final_equity = float(last_valuation["equity"])
    positions = position_snapshot()
    metrics = _metrics_for_result(
        initial_equity=INITIAL_EQUITY_USD,
        final_equity=final_equity,
        elapsed_days=(date.fromisoformat(end_date) - date.fromisoformat(start_date)).days,
        daily_equity=daily_equity,
        closed_trades=closed_trades,
        open_positions=positions,
        friction_costs=friction_costs,
        turnover=turnover,
    )
    metrics["by_prior_close_spy_regime"] = _regime_metrics(daily_equity)
    benchmark = _buy_hold_benchmark(
        spy_bars=spy_rows,
        panel_sessions=panel_sessions,
        scenario=friction_scenario,
    )
    result = result_base()
    result.update(
        {
            "status": "complete",
            "incomplete_date": None,
            "incomplete_reason": None,
            "metrics": metrics,
            "benchmark": benchmark,
            "last_valuation_date": last_valuation["date"],
            "last_valuation": last_valuation,
            "open_positions": positions,
            "pending_intents": {"exits": [], "entries": []},
        }
    )
    if schedule:
        result["continuity"] = continuity()
        result["pending_intents"] = result["continuity"]["pending_intents"]
    return result


def research_utility(
    reference: dict[str, dict[str, Any]],
    candidate: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Compare base/stress candidate receipts with P0 under the frozen utility.

    Each argument maps the scenario ids ``base`` and ``stress`` to the complete
    result returned by :func:`evaluate_policy`.
    """
    required_scenarios = (BASE_COST_SCENARIO.scenario_id, STRESS_COST_SCENARIO.scenario_id)
    for label, results in (("reference", reference), ("candidate", candidate)):
        if not isinstance(results, dict) or set(results) != set(required_scenarios):
            raise ValueError(f"{label} must contain exactly base and stress receipts")

    scenario_comparisons: dict[str, dict[str, Any]] = {}
    incomplete: list[str] = []
    for scenario_id in required_scenarios:
        parent = reference[scenario_id]
        proposed = candidate[scenario_id]
        parent_metrics = parent.get("metrics") if isinstance(parent, dict) else None
        proposed_metrics = proposed.get("metrics") if isinstance(proposed, dict) else None
        if (
            parent.get("status") != "complete"
            or proposed.get("status") != "complete"
            or not isinstance(parent_metrics, dict)
            or not isinstance(proposed_metrics, dict)
            or parent_metrics.get("cagr") is None
            or proposed_metrics.get("cagr") is None
            or parent_metrics.get("max_drawdown") is None
            or proposed_metrics.get("max_drawdown") is None
        ):
            incomplete.append(scenario_id)
            scenario_comparisons[scenario_id] = {"comparable": False, "cagr_gain": None}
            continue
        scenario_comparisons[scenario_id] = {
            "comparable": True,
            "reference_cagr": float(parent_metrics["cagr"]),
            "candidate_cagr": float(proposed_metrics["cagr"]),
            "cagr_gain": float(proposed_metrics["cagr"]) - float(parent_metrics["cagr"]),
            "reference_max_drawdown": float(parent_metrics["max_drawdown"]),
            "candidate_max_drawdown": float(proposed_metrics["max_drawdown"]),
            "candidate_closed_trade_count": int(proposed_metrics.get("closed_trade_count", 0)),
            "reference_closed_trade_count": int(parent_metrics.get("closed_trade_count", 0)),
        }

    if incomplete:
        return {
            "comparable": False,
            "utility": None,
            "reason": "incomplete_full_period_receipt",
            "incomplete_scenarios": incomplete,
            "scenarios": scenario_comparisons,
        }

    gains = [float(scenario_comparisons[key]["cagr_gain"]) for key in required_scenarios]
    active = all(
        int(scenario_comparisons[key]["candidate_closed_trade_count"]) >= 1
        for key in required_scenarios
    )
    drawdown_guard = all(
        float(scenario_comparisons[key]["candidate_max_drawdown"])
        <= float(scenario_comparisons[key]["reference_max_drawdown"]) + 1e-12
        for key in required_scenarios
    )
    utility = max(0.0, min(gains)) if active and drawdown_guard else 0.0
    reasons = []
    if not active:
        reasons.append("candidate_has_no_closed_trade_in_a_cost_scenario")
    if not drawdown_guard:
        reasons.append("candidate_exceeds_reference_drawdown")
    return {
        "comparable": True,
        "utility": utility,
        "reason": "eligible" if not reasons else ";".join(reasons),
        "activity_guard_passed": active,
        "drawdown_guard_passed": drawdown_guard,
        "scenarios": scenario_comparisons,
    }


def aggregate_research_score(proposal_utilities: list[dict[str, Any]]) -> dict[str, Any]:
    """Average exactly two proposal utilities; never turn null into zero."""
    if not isinstance(proposal_utilities, list) or len(proposal_utilities) != 2:
        raise ValueError("ResearchScore requires exactly two proposal utilities")
    if any(not isinstance(item, dict) for item in proposal_utilities):
        raise ValueError("proposal utilities must be objects")
    if any(not item.get("comparable") or item.get("utility") is None for item in proposal_utilities):
        return {
            "comparable": False,
            "research_score": None,
            "denominator": 2,
            "proposal_utilities": [item.get("utility") for item in proposal_utilities],
        }
    utilities = [float(item["utility"]) for item in proposal_utilities]
    if not all(math.isfinite(value) and value >= 0 for value in utilities):
        raise ValueError("proposal utility must be finite and non-negative")
    return {
        "comparable": True,
        "research_score": sum(utilities) / 2.0,
        "denominator": 2,
        "proposal_utilities": utilities,
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_expected_hash(expected: object, actual: str, label: str) -> None:
    if expected is not None and (not isinstance(expected, str) or expected.lower() != actual):
        raise ValueError(f"{label} hash does not match the saved bundle metadata")


def _bar_validity(bars: pd.DataFrame) -> pd.Series:
    numeric = bars[["open", "high", "low", "close", "volume"]].apply(
        pd.to_numeric, errors="coerce"
    )
    finite = pd.Series(
        np.isfinite(numeric.to_numpy(dtype="float64", na_value=np.nan)).all(axis=1),
        index=bars.index,
    )
    positive_prices = (numeric[["open", "high", "low", "close"]] > 0).all(axis=1)
    nonnegative_volume = numeric["volume"] >= 0
    geometry = (
        (numeric["high"] >= numeric[["open", "low", "close"]].max(axis=1))
        & (numeric["low"] <= numeric[["open", "high", "close"]].min(axis=1))
    )
    return finite & positive_prices & nonnegative_volume & geometry


def load_existing_data(data_root: Path) -> dict[str, Any]:
    """Load only saved price, membership and identity data without writes."""
    root = Path(data_root).expanduser().resolve(strict=True)
    paths = {name: root / name for name in INPUT_FILES}
    missing = [name for name, path in paths.items() if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"missing saved research input(s): {', '.join(missing)}")

    input_hashes = {name: _sha256(path) for name, path in paths.items()}
    with paths["bundle_manifest.json"].open("r", encoding="utf-8") as source:
        manifest = json.load(source)
    with paths["prices_provenance.json"].open("r", encoding="utf-8") as source:
        provenance = json.load(source)
    if not isinstance(manifest, dict) or not isinstance(provenance, dict):
        raise ValueError("saved manifest and provenance must be JSON objects")

    expected_bundle_hash = manifest.get("bundle_sha256")
    if (
        not isinstance(expected_bundle_hash, str)
        or re.fullmatch(r"[0-9a-fA-F]{64}", expected_bundle_hash) is None
    ):
        raise ValueError("saved manifest must include a valid bundle_sha256 digest")
    _verify_expected_hash(expected_bundle_hash, input_hashes["pit_bundle.sqlite3"], "database")
    raw_metadata: dict[str, str] = {}
    database_uri = f"{paths['pit_bundle.sqlite3'].as_uri()}?mode=ro"
    connection = sqlite3.connect(database_uri, uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        prices = pd.read_sql_query(
            "SELECT trade_date AS date, ticker, open, high, low, close, volume "
            "FROM price ORDER BY trade_date, ticker",
            connection,
        )
        membership = pd.read_sql_query(
            "SELECT effective_date, ticker, member FROM membership "
            "ORDER BY effective_date, ticker",
            connection,
        )
        raw_metadata = dict(
            connection.execute("SELECT key, value FROM dataset_metadata").fetchall()
        )
    finally:
        connection.close()

    if prices.duplicated(["date", "ticker"]).any():
        raise ValueError("duplicate price key detected")
    if membership.duplicated(["effective_date", "ticker"]).any():
        raise ValueError("duplicate membership key detected")
    for column in ("date", "ticker"):
        if prices[column].isna().any():
            raise ValueError(f"price {column} contains a missing key")
    if membership[["effective_date", "ticker", "member"]].isna().any().any():
        raise ValueError("membership contains a missing key or value")
    if not membership["member"].isin((0, 1)).all():
        raise ValueError("membership member values must be 0 or 1")

    prices["bar_valid"] = _bar_validity(prices)
    for column in ("open", "high", "low", "close", "volume"):
        prices[column] = pd.to_numeric(prices[column], errors="coerce")

    with paths["pit_price_identity_map.csv"].open(
        "r", encoding="utf-8-sig", newline=""
    ) as source:
        reader = csv.DictReader(source)
        if tuple(reader.fieldnames or ()) != IDENTITY_COLUMNS:
            raise ValueError("price identity map has an unexpected header")
        identity_map = list(reader)

    expected_provenance = raw_metadata.get("prices_provenance_sha256")
    expected_identity = raw_metadata.get("price_identity_map_sha256")
    manifest_metadata = manifest.get("metadata", {})
    if isinstance(manifest_metadata, dict):
        expected_provenance = manifest_metadata.get("prices_provenance_sha256", expected_provenance)
        expected_identity = manifest_metadata.get("price_identity_map_sha256", expected_identity)
    _verify_expected_hash(expected_provenance, input_hashes["prices_provenance.json"], "provenance")
    _verify_expected_hash(expected_identity, input_hashes["pit_price_identity_map.csv"], "identity map")

    reference_symbols = manifest.get("non_tradable_reference_symbols", ["IWM", "QQQ", "SPY"])
    if not isinstance(reference_symbols, list) or "SPY" not in reference_symbols:
        raise ValueError("saved manifest must identify SPY as a reference symbol")
    sessions = tuple(sorted(prices.loc[prices["ticker"] == "SPY", "date"].unique()))
    if not sessions:
        raise ValueError("saved price bundle contains no SPY sessions")

    metadata = {key: value for key, value in raw_metadata.items() if key in _EXPOSED_METADATA_KEYS}
    metadata.setdefault("data_cutoff", manifest.get("data_cutoff"))
    metadata.setdefault("bundle_kind", manifest.get("bundle_kind"))
    metadata["non_tradable_reference_symbols"] = tuple(reference_symbols)
    coverage_warnings = {
        "invalid_ohlcv_rows": int((~prices["bar_valid"]).sum()),
        "zero_volume_rows": int((prices["volume"] == 0).sum()),
    }
    return {
        "bars": prices,
        "membership": membership,
        "identity_map": identity_map,
        "sessions": sessions,
        "input_hashes": input_hashes,
        "metadata": metadata,
        "provenance": {
            key: provenance.get(key)
            for key in ("alpaca_feed", "alpaca_adjustment", "price_row_count")
            if key in provenance
        },
        "coverage_warnings": coverage_warnings,
    }


def _known_identities(identity_map: list[dict[str, str]], end: str) -> list[dict[str, str]]:
    return [
        {**row, "admitted_end": min(row["admitted_end"] or "", end)}
        for row in identity_map
        if (row["identity_asof"] or "") <= end and (row["admitted_start"] or "") <= end
    ]


def retrospective_universe(data: dict[str, Any]) -> bool:
    return (
        data["metadata"].get("bundle_kind") == "price_volume_complete_bar_subset_v1"
        or data["metadata"].get("universe_selection") == "full_period_coverage"
    )


def research_prefix_digest(data: dict[str, Any], end: str) -> str:
    """Identify the market observations shared by the optimization and audit bundles."""
    digest = hashlib.sha256()
    for key, column in (("bars", "date"), ("membership", "effective_date")):
        frame = data[key]
        rows = frame.loc[frame[column] <= end]
        # Normalize SQL inference for a prefix with all integral or all valid prices.
        if key == "bars":
            rows = rows.astype({name: "float64" for name in ("open", "high", "low", "close", "volume")})
        # The loader orders observations by date and ticker.
        digest.update(key.encode())
        digest.update(pd.util.hash_pandas_object(rows, index=False).to_numpy(dtype="<u8").tobytes())
    identities = _known_identities(data["identity_map"], end)
    digest.update(json.dumps(identities, sort_keys=True).encode("utf-8"))
    digest.update(json.dumps(data["metadata"]["non_tradable_reference_symbols"]).encode("utf-8"))
    return digest.hexdigest()


def prepare_research_prefix(source_root: Path, output: Path, *, end: str, retrospective_smoke: bool = False) -> None:
    """Export a chronological research prefix without selecting tickers on future coverage."""
    source_root = source_root.resolve(strict=True)
    output = output.resolve()
    if output.exists() or output.is_relative_to(source_root) or source_root.is_relative_to(output):
        raise ValueError("the research export requires a new directory outside the saved source")
    data = load_existing_data(source_root)
    retrospective = retrospective_universe(data)
    if retrospective and not retrospective_smoke:
        raise ValueError("full-period curation is eligible only for an explicitly labeled engineering campaign")
    if end not in data["sessions"]:
        raise ValueError("the research cutoff must be an observed SPY session")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".research-prefix-", dir=output.parent) as staging:
        root = Path(staging) / "bundle"
        root.mkdir()
        database = root / "pit_bundle.sqlite3"
        provenance = {key: value for key, value in data["provenance"].items() if key != "price_row_count"}
        (root / "prices_provenance.json").write_text(json.dumps(provenance, sort_keys=True) + "\n", encoding="utf-8")
        with (root / "pit_price_identity_map.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=IDENTITY_COLUMNS)
            writer.writeheader()
            writer.writerows(_known_identities(data["identity_map"], end))
        with closing(sqlite3.connect(database.as_uri(), uri=True)) as connection:
            source_uri = (source_root / "pit_bundle.sqlite3").as_uri() + "?mode=ro"
            connection.execute("ATTACH DATABASE ? AS saved", (source_uri,))
            connection.execute(
                "CREATE TABLE price AS SELECT trade_date, ticker, open, high, low, close, volume "
                "FROM saved.price WHERE trade_date <= ? ORDER BY trade_date, ticker", (end,),
            )
            connection.execute(
                "CREATE TABLE membership AS SELECT effective_date, ticker, member FROM saved.membership "
                "WHERE effective_date <= ? ORDER BY effective_date, ticker", (end,),
            )
            connection.execute("CREATE TABLE dataset_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.executemany("INSERT INTO dataset_metadata VALUES (?, ?)", (
                ("bundle_kind", "price_volume_chronological_prefix_v1"),
                ("data_cutoff", end),
                ("universe_selection", "full_period_coverage" if retrospective else
                 data["metadata"].get("universe_selection", "source_membership")),
            ))
            connection.commit()
        manifest = {
            "bundle_sha256": _sha256(database),
            "data_cutoff": end,
            "non_tradable_reference_symbols": list(data["metadata"]["non_tradable_reference_symbols"]),
            "metadata": {
                "prices_provenance_sha256": _sha256(root / "prices_provenance.json"),
                "price_identity_map_sha256": _sha256(root / "pit_price_identity_map.csv"),
            },
        }
        (root / "bundle_manifest.json").write_text(json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8")
        root.rename(output)
