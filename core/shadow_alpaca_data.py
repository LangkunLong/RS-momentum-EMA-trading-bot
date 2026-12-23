"""Read-only Alpaca calendar and finalized daily IEX bars for a shadow trial."""

from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from core.price_volume_shadow import FORWARD_MAX, SYMBOL_MAX, _utc

SOURCE = "alpaca:iex:split"
NEW_YORK = ZoneInfo("America/New_York")
CALENDAR_URL = "https://paper-api.alpaca.markets/v2/calendar"
BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
FINALIZATION_DELAY = timedelta(minutes=30)
BOOTSTRAP_SESSIONS = 220


def alpaca_market_client() -> httpx.Client:
    key = os.environ.get("ALPACA_API_KEY")
    secret = os.environ.get("ALPACA_SECRET_KEY")
    if not key or not secret:
        raise ValueError("Alpaca market-data credentials are unavailable")
    return httpx.Client(headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}, timeout=30)


def calendar(client: httpx.Client, start: date, end: date) -> list[dict[str, str]]:
    response = client.get(CALENDAR_URL, params={"start": start.isoformat(), "end": end.isoformat()})
    response.raise_for_status()
    sessions = []
    for row in response.json():
        day = date.fromisoformat(row["date"])
        sessions.append({
            "date": day.isoformat(),
            **{
                key: datetime.combine(day, time.fromisoformat(row[key]), NEW_YORK).astimezone(timezone.utc).isoformat()
                for key in ("open", "close")
            },
        })
    return sorted(sessions, key=lambda value: value["date"])


def _daily_bars(
    client: httpx.Client, symbols: list[str], sessions: list[dict[str, str]], now: datetime,
) -> list[dict[str, Any]]:
    if "SPY" not in symbols or not 2 <= len(symbols) <= SYMBOL_MAX or len(set(symbols)) != len(symbols):
        raise ValueError("request SPY and 1 to 20 distinct fixed equities")
    if not sessions or now < _utc(sessions[-1]["close"]) + FINALIZATION_DELAY:
        raise ValueError("wait 30 minutes after the last session close before reading finalized bars")
    wanted = {session["date"]: [] for session in sessions}
    first = datetime.combine(date.fromisoformat(sessions[0]["date"]), time.min, NEW_YORK)
    end = _utc(sessions[-1]["close"]) + FINALIZATION_DELAY
    response = client.get(BARS_URL, params={
        "symbols": ",".join(sorted(symbols)),
        "timeframe": "1Day",
        "start": first.isoformat(),
        "end": end.isoformat(),
        "adjustment": "split",
        "feed": "iex",
        "limit": 10000,
    })
    response.raise_for_status()
    result = response.json()
    if result.get("next_page_token"):
        raise ValueError("Alpaca returned an unexpected pagination token for the bounded daily cohort")
    for ticker, bars in (result.get("bars") or {}).items():
        if ticker not in symbols:
            raise ValueError("Alpaca returned a symbol outside the cohort")
        for bar in bars:
            day = _utc(bar["t"]).astimezone(NEW_YORK).date().isoformat()
            if day in wanted:
                wanted[day].append({
                    "ticker": ticker,
                    **{key: bar[key[0]] for key in ("open", "high", "low", "close", "volume")},
                })
    return [{"date": day, "bars": prices} for day, prices in wanted.items()]


def bootstrap(client: httpx.Client, symbols: list[str], now: datetime) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Read the last 220 completed sessions and freeze the next twenty exchange sessions."""
    today = now.astimezone(NEW_YORK).date()
    sessions = calendar(client, today - timedelta(days=380), today + timedelta(days=55))
    completed = [session for session in sessions if _utc(session["close"]) + FINALIZATION_DELAY <= now]
    future = [session for session in sessions if _utc(session["open"]) > now]
    lookback, forward = completed[-BOOTSTRAP_SESSIONS:], future[:FORWARD_MAX]
    if len(lookback) != BOOTSTRAP_SESSIONS or len(forward) != FORWARD_MAX:
        raise ValueError("the exchange calendar did not cover the warmup and complete forward window")
    if sessions.index(forward[0]) != sessions.index(lookback[-1]) + 1:
        raise ValueError("an intervening market session lacks finalized bars; start after its close")
    observations = _daily_bars(client, symbols, lookback, now)
    return {"source": SOURCE, "captured_at": now.isoformat(), "observations": observations}, forward


def observation(client: httpx.Client, trial: dict[str, Any], now: datetime) -> dict[str, Any]:
    if trial["source"] != SOURCE or trial["next_session"] is None:
        raise ValueError("Alpaca collection requires a waiting trial registered to the IEX feed")
    current = trial["next_session"]
    rows = _daily_bars(client, trial["symbols"], [current], now)
    return {"source": SOURCE, **rows[0]}
