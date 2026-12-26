"""Offline projection for one manually supervised Alpaca PAPER entry; no broker transport."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, localcontext
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.price_volume_research import PolicySpec, _signal_candidates


VERSION = 1
WINDOW = 220
MAX_SYMBOLS = 5
MAX_LIMIT_USD = Decimal("500.00")
FINALIZATION_DELAY = timedelta(minutes=30)
PREFLIGHT_AGE = timedelta(minutes=1)
SUBMISSION_AGE = timedelta(minutes=2)
NY = ZoneInfo("America/New_York")
SYNTHETIC = "synthetic"
PAPER = "alpaca-paper-caller-attested"
POLICY = PolicySpec()
STRATEGY = {
    "entry_rule": POLICY.entry_rule,
    **POLICY.settings(),
    "regime": "SPY close strictly above inclusive 200-session SMA",
    "ranking": "63-session return descending, ticker ascending",
    "execution": "entry only; no P0 exit execution",
}
SOURCE = {"feed": "iex", "adjustment": "split", "timeframe": "1Day", "currency": "USD"}
CENT = Decimal("0.01")
SYMBOL = re.compile(r"[A-Z][A-Z0-9.-]{0,11}")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
NUMBER = re.compile(r"-?(?:0|[1-9][0-9]{0,10})(?:\.[0-9]{1,12})?")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                       r"(?:\.([0-9]{1,9}))?(?:Z|[+-][0-9]{2}:[0-9]{2})")
BrokerTime = tuple[datetime, int]


def _json(value: Any) -> str:
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _digest(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("ascii")).hexdigest()


def _check(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def _shape(value: Any, fields: str, name: str, *, native: bool = False) -> dict[str, Any]:
    keys = set(fields.split())
    _check(isinstance(value, dict) and (keys <= value.keys() if native else keys == value.keys()), f"invalid {name}")
    return value


def _token(value: Any, name: str) -> str:
    _check(isinstance(value, str) and bool(TOKEN.fullmatch(value)), f"invalid {name}")
    return value


def _day(value: Any) -> date:
    _check(isinstance(value, str) and date.fromisoformat(value).isoformat() == value, "invalid session date")
    return date.fromisoformat(value)


def _broker_time(value: Any) -> BrokerTime:
    match = TIMESTAMP.fullmatch(value) if isinstance(value, str) else None
    _check(match is not None, "expected timezone-aware timestamp with at most 9 fractional digits")
    instant = datetime.fromisoformat(value).astimezone(timezone.utc)
    # datetime truncates fractions past six digits. Preserve the remainder for comparison.
    nanos = (match.group(1) or "").ljust(9, "0")
    return instant, int(nanos[-3:])


def _utc(value: Any) -> datetime:
    instant, extra_nanos = _broker_time(value)
    _check(extra_nanos == 0, "operator timestamps must be exact to microseconds")
    return instant


def _broker_iso(value: BrokerTime) -> str:
    instant, extra_nanos = value
    if extra_nanos == 0:
        return instant.isoformat()
    return instant.isoformat(timespec="microseconds")[:-6] + f"{extra_nanos:03d}+00:00"


def _number(value: Any, name: str, *, positive: bool = True) -> Decimal:
    _check(type(value) in (str, int, float) and bool(NUMBER.fullmatch(str(value))), f"invalid {name}")
    result = Decimal(str(value))
    _check(not positive or result > 0, f"{name} must be positive")
    return result


def _dec(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _symbol(value: Any) -> str:
    _check(isinstance(value, str) and bool(SYMBOL.fullmatch(value)), "invalid ticker")
    return value


def _plan(raw: Any) -> dict[str, Any]:
    raw = _shape(raw, "pilot_id evidence_mode account_ref cohort max_limit_usd strategy_sha256 source_sha256", "plan")
    _token(raw["pilot_id"], "pilot id")
    _token(raw["account_ref"], "account reference")
    _check(raw["evidence_mode"] in (SYNTHETIC, PAPER), "unknown evidence mode")
    cohort = raw["cohort"]
    _check(isinstance(cohort, list) and 1 <= len(cohort) <= MAX_SYMBOLS, "cohort must contain 1 to 5 approved equities")
    symbols = [_symbol(symbol) for symbol in cohort]
    _check(symbols == sorted(set(symbols)) and not set(symbols) & {"SPY", "QQQ", "IWM"},
           "cohort must be sorted and unique, without reference ETFs")
    cap = _number(raw["max_limit_usd"], "USD cap")
    _check(CENT <= cap <= MAX_LIMIT_USD and cap == cap.quantize(CENT), "cap must be $0.01 to $500.00 in cents")
    identity = specification()
    _check(all(raw[key] == identity[key] for key in ("strategy_sha256", "source_sha256")),
           "plan does not bind this frozen strategy and source")
    return {**raw, "max_limit_usd": format(cap, ".2f")}


def specification() -> dict[str, Any]:
    """Freeze both the rule and the exact local implementation; no self-reported revision."""
    names = (Path(__file__), Path(__file__).with_name("price_volume_research.py"))
    files = {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in names}
    return {
        "version": VERSION, "strategy": STRATEGY.copy(), "strategy_sha256": _digest(STRATEGY),
        "source": SOURCE.copy(), "source_files": files, "source_sha256": _digest({"market_data": SOURCE, "files": files}),
    }


def _account(raw: Any, plan: dict[str, Any], *, clear: bool) -> tuple[datetime, dict[str, dict[str, str]]]:
    raw = _shape(raw, "evidence_mode account_ref observed_at positions open_order_ids", "account snapshot")
    _check(raw["evidence_mode"] == plan["evidence_mode"] and raw["account_ref"] == plan["account_ref"],
           "account snapshot is from another mode or account")
    _check(isinstance(raw["positions"], list), "missing complete positions list")
    _check(isinstance(raw["open_order_ids"], list), "missing complete open orders list")
    order_ids = [_token(value, "open order id") for value in raw["open_order_ids"]]
    _check(len(order_ids) == len(set(order_ids)) and (not clear or not order_ids), "account has open or duplicate orders")
    result: dict[str, dict[str, str]] = {}
    asset_ids = set()
    for item in raw["positions"]:
        item = _shape(item, "symbol qty side asset_id asset_class", "native position", native=True)
        symbol = _symbol(item["symbol"])
        asset_id = _token(item["asset_id"], "position asset ID")
        _check(item["side"] == "long" and item["asset_class"] == "us_equity",
               "pilot requires native long US equity positions")
        _check(symbol not in result and asset_id not in asset_ids, "duplicate symbol or asset ID in positions")
        asset_ids.add(asset_id)
        result[symbol] = {"asset_id": asset_id, "qty": _dec(_number(item["qty"], "position quantity"))}
    return _utc(raw["observed_at"]), dict(sorted(result.items()))


def _market(raw: Any, plan: dict[str, Any], decision_at: datetime) -> tuple[dict[str, Any], dict[str, Any]]:
    raw = _shape(raw, "source evidence_mode captured_at sessions bars", "market evidence")
    _check(raw["source"] == SOURCE and raw["evidence_mode"] == plan["evidence_mode"],
           "market evidence is from another source or mode")
    captured_at = _utc(raw["captured_at"])
    _check(isinstance(raw["sessions"], list) and len(raw["sessions"]) == WINDOW + 1,
           "need exactly 220 finalized exchange sessions and their immediate successor")
    sessions, intervals = [], []
    for row in raw["sessions"]:
        row = _shape(row, "date open close", "calendar row")
        day, start, close = _day(row["date"]), _utc(row["open"]), _utc(row["close"])
        local_open, local_close = start.astimezone(NY), close.astimezone(NY)
        _check(day.weekday() < 5 and local_open.date() == local_close.date() == day
               and local_open.time() == time(9, 30) and local_close.time() in (time(13), time(16)),
               "calendar must identify a regular or early-close US market session in New York")
        _check(not sessions or timedelta(0) < day - sessions[-1] <= timedelta(days=7),
               "calendar must strictly increase without implausible gaps")
        sessions.append(day)
        intervals.append((start, close))
    start, close = intervals[-1]
    _check(intervals[-2][1] + FINALIZATION_DELAY <= captured_at <= decision_at < close - PREFLIGHT_AGE
           and captured_at < start, "capture must follow finalization and precede the next regular session")
    symbols = sorted(["SPY", *plan["cohort"]])
    native_fields = "t o h l c v"
    incoming = raw["bars"]
    _check(isinstance(incoming, dict) and set(incoming) == set(symbols), "bars must exactly match the frozen cohort + SPY")
    dates = set(sessions[:-1])
    normalized: dict[str, dict[str, Any]] = {}
    for symbol in symbols:
        _check(isinstance(incoming[symbol], list) and len(incoming[symbol]) == WINDOW,
               "exactly 220 bars per symbol required")
        by_date = {}
        for row in incoming[symbol]:
            row = _shape(row, native_fields, "daily bar", native=True)
            stamp = _utc(row["t"]).astimezone(NY)
            day = stamp.date()
            _check(stamp.time() == time.min and day in dates and day not in by_date,
                   "bar must be unique and aligned to exchange-local midnight")
            opening, high, low, close_bar, volume = (_number(row[key], key) for key in ("o", "h", "l", "c", "v"))
            _check(low <= min(opening, close_bar) <= max(opening, close_bar) <= high and volume == int(volume),
                   "inconsistent OHLC or non-integer volume")
            by_date[day] = {key: _dec(value) for key, value in
                            zip(("open", "high", "low", "close", "volume"), (opening, high, low, close_bar, volume),
                                strict=True)}
        normalized[symbol] = {key.isoformat(): by_date[key] for key in sorted(by_date)}
    days = tuple(day.isoformat() for day in sessions[:-1])
    panel = {
        "source": SOURCE, "mode": plan["evidence_mode"], "captured_at": captured_at.isoformat(),
        "sessions": [{"date": day.isoformat(), "open": a.isoformat(), "close": b.isoformat()}
                     for day, (a, b) in zip(sessions, intervals, strict=True)],
        "bars": normalized,
    }
    return panel, {"days": days, "open": start, "close": close, "captured_at": captured_at}


def _decision(raw: dict[str, Any], plan: dict[str, Any], previous: dict[str, Any] | None,
              feedback: dict[str, Any] | None,
              known_calendars: list[dict[str, dict[str, str]]]) -> dict[str, Any]:
    raw = _shape(raw, "kind decided_at market account", "decision event")
    decided_at = _utc(raw["decided_at"])
    panel, context = _market(raw["market"], plan, decided_at)
    sessions = {row["date"]: row for row in panel["sessions"]}
    for prior in known_calendars:
        first, last = max(min(prior), min(sessions)), min(max(prior), max(sessions))
        # Compare the complete overlapping ranges, including dates known not to be exchange sessions.
        # Do not invent continuity across gaps in previously observed, disjoint date ranges.
        old_overlap = {day: row for day, row in prior.items() if first <= day <= last}
        new_overlap = {day: row for day, row in sessions.items() if first <= day <= last}
        _check(old_overlap == new_overlap, "exchange session facts contradict the prior decision")
    observed_at, holdings = _account(raw["account"], plan, clear=True)
    _check(context["captured_at"] <= observed_at <= decided_at and decided_at - observed_at <= PREFLIGHT_AGE,
           "decision needs a contemporaneous positions/orders snapshot")
    if previous is not None:
        _check(panel["sessions"][-2]["date"] >= previous["execution_session"]["date"]
               and decided_at > _utc(previous["decided_at"]), "next decision must use a later finalized market session")
        _check(holdings == (feedback or previous)["holdings"], "holdings disagree with the preceding projection")
        _check(feedback is None or _utc(feedback["observed_at"]) <= observed_at,
               "next decision account snapshot predates the reconciled feedback")
    days = context["days"]
    rows = {symbol: {day: {**{key: float(value) for key, value in bar.items()}, "bar_valid": True}
                     for day, bar in bars.items()} for symbol, bars in panel["bars"].items()}
    spy = rows["SPY"]
    regime_on = spy[days[-1]]["close"] > sum(spy[day]["close"] for day in days[-200:]) / 200
    candidates = _signal_candidates(
        data={}, policy=POLICY, day_index=WINDOW - 1, sessions=days, rows_by_ticker=rows,
        events_by_ticker={symbol: [(days[0], 1)] for symbol in plan["cohort"]},
        held_tickers=set(holdings), regime_on=regime_on,
    )
    candidate = candidates[0]["ticker"] if candidates else None
    decision = {
        "pilot_plan_sha256": _digest(plan), "strategy_sha256": plan["strategy_sha256"],
        "source_sha256": plan["source_sha256"], "market_sha256": _digest(panel),
        "decided_at": decided_at.isoformat(), "account_snapshot_at": observed_at.isoformat(),
        "signal_date": days[-1], "execution_session": panel["sessions"][-1],
        "previous_decision_sha256": previous["decision_sha256"] if previous else None,
        "previous_feedback_sha256": feedback["feedback_sha256"] if feedback else None,
        "holdings": holdings, "regime_on": regime_on, "selected": candidate,
        "action": "hold",
        "reason": "regime_off" if not regime_on else "no_unheld_breakout",
    }
    if candidate is not None:
        # No chase: never exceed the signal close or separately approved plan cap.
        limit_price = min(Decimal(panel["bars"][candidate][days[-1]]["close"]),
                          Decimal(plan["max_limit_usd"])).quantize(CENT, rounding=ROUND_DOWN)
        if feedback:
            decision.update(reason="pilot_trade_already_reconciled")
        elif limit_price >= Decimal("1.00"):  # Sub-dollar tick sizes intentionally unsupported.
            decision.update(action="entry_preview", reason="top_unheld_breakout", limit_price=format(limit_price, ".2f"))
        else:
            decision.update(reason="sub_dollar_limit_unsupported")
    decision["decision_sha256"] = _digest(decision)
    known_calendars.append(sessions)
    return decision


def _preview(decision: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any] | None:
    if decision["action"] != "entry_preview":
        return None
    session = decision["execution_session"]
    expiry = _utc(session["close"]) - PREFLIGHT_AGE
    result = {
        "purpose": "one supervised PAPER entry only",
        "evidence_mode": plan["evidence_mode"], "account_ref": plan["account_ref"],
        "decision_sha256": decision["decision_sha256"], "session_date": session["date"],
        "not_before": session["open"], "expires_at": expiry.isoformat(),
        "order": {
            "symbol": decision["selected"], "side": "buy", "qty": "1", "type": "limit",
            "limit_price": decision["limit_price"], "time_in_force": "day", "extended_hours": False,
            "client_order_id": "rsi-pp-" + _digest({"namespace": "one-shot-paper-v1",
                                                   "pilot_id": plan["pilot_id"]})[:40],
        },
    }
    return {**result, "intent_sha256": _digest(result)}


def _approval(raw: Any, preview: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    raw = _shape(raw, "kind approved_at expires_at intent_sha256 owner_approval_ref", "owner approval event")
    approved_at, expiry = _utc(raw["approved_at"]), _utc(raw["expires_at"])
    _token(raw["owner_approval_ref"], "owner approval reference")
    _check(raw["intent_sha256"] == preview["intent_sha256"] and expiry == _utc(preview["expires_at"]),
           "approval must bind the exact preview and expiry")
    _check(_utc(decision["decided_at"]) <= approved_at < expiry, "approval is stale or premature")
    return raw


def _attempt(raw: Any, preview: dict[str, Any], decision: dict[str, Any],
             plan: dict[str, Any], approval: dict[str, Any]) -> dict[str, Any]:
    raw = _shape(raw, "kind reserved_at intent_sha256 account client_lookup", "manual attempt reservation")
    reserved_at, expiry, start = _utc(raw["reserved_at"]), _utc(preview["expires_at"]), _utc(preview["not_before"])
    _check(raw["intent_sha256"] == preview["intent_sha256"] and start <= reserved_at < expiry
           and _utc(approval["approved_at"]) <= reserved_at, "attempt is unauthorized or outside the approved session")
    observed_at, holdings = _account(raw["account"], plan, clear=True)
    lookup = _shape(raw["client_lookup"], "client_order_id result observed_at", "client ID lookup")
    lookup_at = _utc(lookup["observed_at"])
    _check(lookup["client_order_id"] == preview["order"]["client_order_id"] and lookup["result"] == "not_found"
           and _utc(approval["approved_at"]) <= observed_at <= lookup_at <= reserved_at
           and reserved_at - observed_at <= PREFLIGHT_AGE and holdings == decision["holdings"],
           "attempt needs fresh unchanged holdings, no open orders, and a definite native client ID miss")
    return raw


def _order(raw: Any, preview: dict[str, Any], reserved_at: datetime,
           session: dict[str, str]) -> dict[str, Any]:
    fields = ("id client_order_id status symbol asset_id asset_class side qty type time_in_force limit_price "
              "extended_hours filled_qty filled_avg_price created_at submitted_at filled_at updated_at "
              "replaces replaced_by replaced_at canceled_at expired_at failed_at order_class")
    raw = _shape(raw, fields, "native order", native=True)
    plain_limit_exclusions = (
        "notional", "advanced_instructions", "routing", "algorithm", "stop_price", "trail_price", "trail_percent",
        "hwm", "take_profit", "stop_loss", "take_profit_limit_price", "stop_loss_limit_price", "stop_loss_stop_price",
        "group_id", "group_role",
    )
    _check(all(raw.get(key) is None for key in plain_limit_exclusions) and raw.get("legs") in (None, [])
           and raw.get("position_intent") in (None, "buy_to_open"),
           "native order has execution facts incompatible with a simple buy limit")
    _check(raw["status"] == "filled" and all(raw[key] is None for key in
           ("replaces", "replaced_by", "replaced_at", "canceled_at", "expired_at", "failed_at"))
           and raw["asset_class"] == "us_equity" and raw["order_class"] in ("", "simple"),
           "order lacks a consistent, unreplaced, fully filled, simple equity terminal state")
    expected = preview["order"]
    _check(all(raw[key] == expected[key] for key in ("client_order_id", "symbol", "side", "type", "time_in_force"))
           and raw["extended_hours"] is False and _number(raw["qty"], "order quantity") == 1
           and _number(raw["filled_qty"], "filled quantity") == 1
           and _number(raw["limit_price"], "order limit") == Decimal(expected["limit_price"]),
           "native order differs from approved intent")
    _check(raw.get("order_type") in (None, expected["type"]), "conflicting native order type")
    created, submitted, filled, updated = (_broker_time(raw[key]) for key in
                                          ("created_at", "submitted_at", "filled_at", "updated_at"))
    _check((reserved_at, 0) <= submitted < (_utc(preview["expires_at"]), 0)
           and submitted <= (reserved_at + SUBMISSION_AGE, 0)
           and (reserved_at, 0) <= created <= filled and submitted <= filled < (_utc(session["close"]), 0)
           and filled <= updated,
           "order timestamps are outside the approved attempt or not causal")
    expires = _broker_time(raw["expires_at"]) if raw.get("expires_at") is not None else None
    _check(expires is None or filled <= expires, "native order fill is after its reported expiry")
    average = _number(raw["filled_avg_price"], "average filled price")
    _check(average <= Decimal(expected["limit_price"]), "native average exceeds the approved limit")
    return {"id": _token(raw["id"], "native order id"), "asset_id": _token(raw["asset_id"], "order asset ID"),
            "created_at": created, "submitted_at": submitted, "filled_at": filled, "updated_at": updated,
            "average": average, "expires_at": expires}


def _fill_pages(raw: Any, preview: dict[str, Any], order: dict[str, Any],
                seen_at: datetime) -> tuple[list[str], Decimal]:
    raw = _shape(raw, "after until direction activity_type page_size pages", "FILL query transcript")
    start, end = _utc(raw["after"]), _utc(raw["until"])
    _check(raw["direction"] == "asc" and raw["activity_type"] == "FILL"
           and start == _utc(preview["not_before"]) - timedelta(seconds=1)
           and order["filled_at"] < (end, 0) and end == seen_at,
           "FILL query must cover the regular session through the after-position snapshot")
    size, pages = raw["page_size"], raw["pages"]
    _check(type(size) is int and 1 <= size <= 100 and isinstance(pages, list) and 2 <= len(pages) <= 100,
           "incomplete or unsupported FILL pagination")
    seen: dict[str, str] = {}
    target = []
    cursor = None
    used_cursors = set()
    last_timestamp = (start, 0)
    for index, page in enumerate(pages):
        page = _shape(page, "page_token rows", "FILL page")
        rows = page["rows"]
        _check(page["page_token"] == cursor and cursor not in used_cursors and isinstance(rows, list)
               and len(rows) <= size and bool(rows) == (index < len(pages) - 1),
               "FILL pages must advance by last ID to an explicit empty terminal page")
        used_cursors.add(cursor)
        for row in rows:
            fields = "activity_type id order_id symbol side type transaction_time qty price cum_qty leaves_qty"
            row = _shape(row, fields, "native FILL activity", native=True)
            # Do not ignore a malformed unrelated row: its purported symbol cannot be trusted to
            # establish that the complete account activity window excludes a second target order.
            identifier = _token(row["id"], "FILL id")
            row_order_id = _token(row["order_id"], "FILL order id")
            symbol = _symbol(row["symbol"])
            quantity, price = _number(row["qty"], "FILL quantity"), _number(row["price"], "FILL price")
            cumulative = _number(row["cum_qty"], "FILL cumulative quantity")
            remaining = _number(row["leaves_qty"], "FILL leaves quantity", positive=False)
            instant = _broker_time(row["transaction_time"])
            _check(row["activity_type"] == "FILL" and row["side"] in ("buy", "sell")
                   and (start, 0) < instant < (end, 0) and quantity <= cumulative and price > 0
                   and remaining >= 0 and row["type"] == ("fill" if remaining == 0 else "partial_fill")
                   and row.get("order_status") in (None, "filled" if remaining == 0 else "partially_filled"),
                   "invalid native FILL activity")
            signature = _digest(row)
            if identifier in seen:
                _check(seen[identifier] == signature, "conflicting FILL activity with duplicate ID")
                continue
            seen[identifier] = signature
            _check(last_timestamp <= instant, "out-of-order FILL activity")
            last_timestamp = instant
            if row_order_id != order["id"]:
                _check(symbol != preview["order"]["symbol"], "additional order filled for the target symbol")
                continue
            _check(symbol == preview["order"]["symbol"] and row["side"] == "buy"
                   and order["submitted_at"] <= instant <= order["filled_at"],
                   "FILL does not match approved symbol, side or timestamps")
            target.append(row)
        if rows:
            cursor = rows[-1]["id"]
    _check(bool(target), "native order has no matching FILL activities")
    units, value, limit_price = Decimal(0), Decimal(0), Decimal(preview["order"]["limit_price"])
    for index, row in enumerate(target):
        quantity, price = _number(row["qty"], "FILL quantity"), _number(row["price"], "FILL price")
        units += quantity
        value += price * quantity
        remaining = _number(row["leaves_qty"], "FILL leaves quantity", positive=False)
        _check(price <= limit_price and units <= 1 and remaining == 1 - units
               and _number(row["cum_qty"], "FILL cumulative quantity") == units
               and row["type"] == ("fill" if index == len(target) - 1 else "partial_fill"),
               "FILL activity price, type, cumulative units or remaining units disagree")
    _check(units == 1 and value <= limit_price, "FILL activities must total exactly one share at or below limit")
    average = order["average"]
    # Allow normal rounding of the broker aggregate to its recorded precision (at least four decimal places).
    rounding = Decimal(1).scaleb(min(-4, average.as_tuple().exponent)) / 2
    _check(abs(average - value) <= rounding, "native average and quantity-weighted FILL price disagree")
    return [row["id"] for row in target], value


def _feedback(raw: Any, preview: dict[str, Any], attempt: dict[str, Any], plan: dict[str, Any],
              decision: dict[str, Any]) -> dict[str, Any]:
    fields = "kind intent_sha256 account order_by_client_id order_by_id fill_query"
    raw = _shape(raw, fields, "receipt event")
    _check(raw["intent_sha256"] == preview["intent_sha256"], "receipt is for another intent")
    reserved_at = _utc(attempt["reserved_at"])
    submitted_order = _order(raw["order_by_client_id"], preview, reserved_at, decision["execution_session"])
    broker_order = _order(raw["order_by_id"], preview, reserved_at, decision["execution_session"])
    client_expiry, broker_expiry = submitted_order.pop("expires_at"), broker_order.pop("expires_at")
    _check(submitted_order == broker_order
           and (client_expiry is None or broker_expiry is None or client_expiry == broker_expiry),
           "client-ID and order-ID lookups disagree")
    observed_at, holdings = _account(raw["account"], plan, clear=True)
    expected = {**decision["holdings"], preview["order"]["symbol"]: {"asset_id": broker_order["asset_id"], "qty": "1"}}
    _check((observed_at, 0) > broker_order["filled_at"] and (observed_at, 0) >= broker_order["updated_at"]
           and holdings == expected,
           "after-position snapshot is not a +1 share delta with all other holdings unchanged")
    ids, price = _fill_pages(raw["fill_query"], preview, broker_order, observed_at)
    result = {
        "evidence_grade": "synthetic_fixture" if plan["evidence_mode"] == SYNTHETIC else "caller_attested_reconciliation",
        "decision_sha256": decision["decision_sha256"], "intent_sha256": preview["intent_sha256"],
        "client_order_id": preview["order"]["client_order_id"], "order_id": broker_order["id"],
        "fill_ids": ids, "symbol": preview["order"]["symbol"], "asset_id": broker_order["asset_id"], "qty": "1",
        "weighted_fill_price": _dec(price), "limit_price": preview["order"]["limit_price"],
        "filled_at": _broker_iso(broker_order["filled_at"]), "observed_at": observed_at.isoformat(),
        "receipt_sha256": _digest(raw), "holdings": holdings,
        "broker_authenticated": False, "performance_evidence": False,
    }
    return {**result, "feedback_sha256": _digest(result)}


def project(document: Any) -> dict[str, Any]:
    """Pure replay. Never dispatches, retries, or emits permission to dispatch again."""
    doc = _shape(document, "plan events", "pilot journal")
    with localcontext() as context:
        context.prec = 48
        plan = _plan(doc["plan"])
        events = doc["events"]
        _check(isinstance(events, list) and len(events) <= 100, "invalid bounded event list")
        decision = preview = entry = approval = attempt = feedback = retired_at = None
        known_calendars: list[dict[str, dict[str, str]]] = []
        tip = _digest({"version": VERSION, "plan": plan})
        for event in events:
            _check(isinstance(event, dict), "invalid event")
            kind = event.get("kind")
            if kind == "decision":
                _check(preview is None or feedback is not None, "unresolved preview/reservation blocks a new decision")
                _check(retired_at is None or _utc(event.get("decided_at")) >= retired_at,
                       "fresh decision predates observed preview expiry")
                decision = _decision(event, plan, decision, feedback, known_calendars)
                preview = _preview(decision, plan)
                retired_at = None
                if preview is not None:
                    entry = {"symbol": decision["selected"], "signal_date": decision["signal_date"],
                             "session_date": preview["session_date"], "expires_at": preview["expires_at"],
                             "limit_price": decision["limit_price"]}
                elif feedback is None:
                    entry = None
            elif kind == "retire_expired_preview":
                _check(preview is not None and approval is None and attempt is None,
                       "only an unapproved, unreserved preview can be retired")
                _shape(event, "kind intent_sha256 checked_at", "preview retirement")
                retired_at = _utc(event["checked_at"])
                _check(event["intent_sha256"] == preview["intent_sha256"]
                       and retired_at >= _utc(preview["expires_at"]), "retirement requires observed expiry of exact preview")
                preview = None
            elif kind == "approval":
                _check(preview is not None and approval is None, "no pending, unapproved preview")
                approval = _approval(event, preview, decision)
            elif kind == "reserve_attempt":
                _check(preview is not None and approval is not None and attempt is None,
                       "no preview approved for a new attempt; reconcile reserved client order ID")
                attempt = _attempt(event, preview, decision, plan, approval)
            elif kind == "receipt":
                if feedback:
                    _check(_digest(event) == feedback["receipt_sha256"], "conflicting receipt for a reconciled pilot")
                    continue  # Exact replay must not change the projected state or its digest.
                _check(attempt is not None and preview is not None, "receipt has no bound attempt; no feedback")
                feedback = _feedback(event, preview, attempt, plan, decision)
            else:
                raise ValueError("unknown event kind")
            tip = _digest({"previous": tip, "event": event})
        status = ("reserved_reconcile_only" if attempt and not feedback else
                  "approved_not_dispatched" if approval and not feedback else
                  "awaiting_exact_owner_approval" if preview and not feedback else
                  "follow_up_observed" if feedback and decision["previous_feedback_sha256"] else
                  "fill_reconciled" if feedback else "preview_expired" if retired_at else
                  "hold" if decision else "awaiting_decision")
        return {
            "evidence_mode": plan["evidence_mode"], "journal_sha256": tip,
            "status": status, "decision": decision, "intent_preview": preview, "feedback": feedback,
            "entry_summary": (entry | {"approved_at": _utc(approval["approved_at"]).isoformat() if approval else None}
                              if entry is not None else None),
            "reserved_client_order_id": attempt["client_lookup"]["client_order_id"] if attempt else None,
            "transport": "none", "broker_authenticated": False,
        }


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        _check(key not in result, "duplicate JSON keys")
        result[key] = value
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("spec", "project"))
    args = parser.parse_args()
    try:
        result = specification() if args.action == "spec" else project(json.load(sys.stdin, object_pairs_hook=_unique_pairs))
        print(_json(result))
    except (ValueError, OSError) as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
