"""Shared pytest fixtures for the CANSLIM trading bot test suite."""

from __future__ import annotations

import os
import csv
import hashlib
import json
import sqlite3
import shutil
from pathlib import Path
from uuid import uuid4

import pandas as pd
import pytest


_TEST_TMP_ROOT = Path(__file__).resolve().parents[1] / ".artifacts" / "pytest" / "tmp_test_roots"


def _configured_test_tmp_root() -> Path:
    override = os.environ.get("AGENT_LOOP_TEST_TMP_ROOT")
    if override is None:
        return _TEST_TMP_ROOT
    configured = Path(override)
    if not configured.is_absolute():
        raise pytest.UsageError("AGENT_LOOP_TEST_TMP_ROOT must be absolute")
    resolved = configured.resolve()
    source_root = Path(__file__).resolve().parents[1]
    if resolved == source_root or resolved.is_relative_to(source_root):
        raise pytest.UsageError("AGENT_LOOP_TEST_TMP_ROOT must be outside source")
    return resolved


@pytest.fixture()
def tmp_path() -> Path:
    """Provide a writable per-test directory outside confined candidate source.

    Pytest's built-in ``tmp_path`` has been flaky on this Windows environment
    during session cleanup, causing false-negative test failures unrelated to
    application logic. Local runs retain the repo-local default; the agent-loop
    controller supplies its isolated writable root to confined workers.
    """
    test_tmp_root = _configured_test_tmp_root()
    test_tmp_root.mkdir(parents=True, exist_ok=True)
    path = test_tmp_root / f"test_{uuid4().hex}"
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture()
def mock_opportunity() -> dict:
    """Return a standard CANSLIM opportunity result dict with all required fields.

    This mirrors the structure produced by core/canslim/core.py evaluate_canslim()
    and consumed by enhanced_scanner.export_results_to_csv().
    """
    return {
        "symbol": "AAPL",
        "rs_score": 95.0,
        "total_score": 85.0,
        "scores": {
            "C": 0.8,
            "A": 0.9,
            "N": 1.0,
            "S": 0.7,
            "L": 0.9,
            "I": 0.8,
            "M": 1.0,
        },
        "metrics": {
            "current_growth": 0.30,
            "annual_growth": 0.25,
            "revenue_growth": 0.20,
            "proximity_to_high": 0.99,
            "avg_volume_50": 75_000_000,
            "shares_outstanding": 15_000_000_000,
            "roe": 0.145,
            "s_metrics": {"up_down_volume_ratio": 1.4},
        },
    }


@pytest.fixture()
def research_bundle_factory():
    """Build an isolated price/membership bundle for recursive research tests."""

    def create_bundle(
        root: Path,
        *,
        start: str = "2020-01-02",
        end: str = "2025-12-31",
        duplicate_price: bool = False,
        missing_bundle_hash: bool = False,
        invalid_bar: tuple[str, str] | None = None,
        zero_volume: tuple[str, str] | None = None,
    ) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        bundle_path = root / "pit_bundle.sqlite3"
        dates = pd.bdate_range(start, end)
        price_rows: list[tuple[str, str, float, float, float, float, float]] = []
        for offset, day in enumerate(dates):
            day_text = day.date().isoformat()
            for ticker, base, slope in (("SPY", 100.0, 0.03), ("AAA", 20.0, 0.02), ("BBB", 40.0, 0.015)):
                close = base + offset * slope
                open_price = close - 0.05
                high = close + 0.2
                low = close - 0.2
                volume = 1_000_000.0
                if zero_volume == (ticker, day_text):
                    volume = 0.0
                if invalid_bar == (ticker, day_text):
                    high = close - 1.0
                price_rows.append((day_text, ticker, open_price, high, low, close, volume))
        if duplicate_price:
            price_rows.append(price_rows[0])

        membership_rows = [
            (dates[0].date().isoformat(), ticker, 1)
            for ticker in ("AAA", "BBB")
        ]
        provenance_path = root / "prices_provenance.json"
        provenance = {
            "alpaca_feed": "SIP",
            "alpaca_adjustment": "SPLIT",
            "price_row_count": len(price_rows),
            "spy_first_date": dates[0].date().isoformat(),
            "spy_last_date": dates[-1].date().isoformat(),
        }
        provenance_path.write_text(json.dumps(provenance, sort_keys=True), encoding="utf-8")

        identity_path = root / "pit_price_identity_map.csv"
        identity_columns = (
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
        with identity_path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=identity_columns)
            writer.writeheader()

        provenance_hash = hashlib.sha256(provenance_path.read_bytes()).hexdigest()
        identity_hash = hashlib.sha256(identity_path.read_bytes()).hexdigest()
        with sqlite3.connect(bundle_path) as connection:
            connection.executescript(
                """
                CREATE TABLE price (
                    trade_date TEXT NOT NULL, ticker TEXT NOT NULL,
                    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,
                    close REAL NOT NULL, volume REAL NOT NULL
                );
                CREATE TABLE membership (
                    effective_date TEXT NOT NULL, ticker TEXT NOT NULL,
                    member INTEGER NOT NULL
                );
                CREATE TABLE dataset_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE fundamentals (ticker TEXT, payload TEXT);
                """
            )
            connection.executemany("INSERT INTO price VALUES (?, ?, ?, ?, ?, ?, ?)", price_rows)
            connection.executemany("INSERT INTO membership VALUES (?, ?, ?)", membership_rows)
            connection.executemany(
                "INSERT INTO dataset_metadata VALUES (?, ?)",
                (
                    ("bundle_kind", "synthetic_price_volume_test"),
                    ("data_cutoff", dates[-1].date().isoformat()),
                    ("non_tradable_reference_symbols_json", '["IWM","QQQ","SPY"]'),
                    ("prices_provenance_sha256", provenance_hash),
                    ("price_identity_map_sha256", identity_hash),
                ),
            )
            connection.execute("INSERT INTO fundamentals VALUES ('AAA', 'must not be read')")

        bundle_hash = hashlib.sha256(bundle_path.read_bytes()).hexdigest()
        manifest = {
            "bundle_sha256": bundle_hash,
            "data_cutoff": dates[-1].date().isoformat(),
            "non_tradable_reference_symbols": ["IWM", "QQQ", "SPY"],
            "coverage": {
                "price": {"rows": len(price_rows), "symbols": 3},
                "membership": {"events": len(membership_rows), "symbols": 2},
            },
        }
        if missing_bundle_hash:
            manifest.pop("bundle_sha256")
        (root / "bundle_manifest.json").write_text(
            json.dumps(manifest, sort_keys=True), encoding="utf-8"
        )
        return root

    return create_bundle


@pytest.fixture()
def synthetic_research_bundle(tmp_path: Path, research_bundle_factory) -> Path:
    """Provide the full 2020–2025 synthetic panel fixture."""
    return research_bundle_factory(tmp_path / "synthetic-research-bundle")


@pytest.fixture()
def price_volume_market_factory():
    """Create small deterministic in-memory panels for causal evaluator tests."""

    def create_market(
        *,
        sessions: int = 330,
        tickers: tuple[str, ...] = ("AAA", "BBB"),
        price_paths: dict[str, list[float]] | None = None,
        close_overrides: dict[tuple[str, int], float] | None = None,
        open_overrides: dict[tuple[str, int], float] | None = None,
        high_overrides: dict[tuple[str, int], float] | None = None,
        volume_overrides: dict[tuple[str, int], float] | None = None,
        missing_bars: set[tuple[str, int]] | None = None,
        zero_volume_bars: set[tuple[str, int]] | None = None,
        membership_events: dict[str, list[tuple[int, int]]] | None = None,
        identity_map: list[dict[str, str]] | None = None,
    ) -> dict:
        dates = pd.bdate_range("2020-01-02", periods=sessions).date
        close_overrides = close_overrides or {}
        open_overrides = open_overrides or {}
        high_overrides = high_overrides or {}
        volume_overrides = volume_overrides or {}
        missing_bars = missing_bars or set()
        zero_volume_bars = zero_volume_bars or set()
        price_paths = price_paths or {}
        rows = []
        for index, day in enumerate(dates):
            for ticker in ("SPY", *tickers):
                if ticker == "SPY":
                    close = 100.0 + index * 0.1
                elif ticker in price_paths:
                    path = price_paths[ticker]
                    close = path[min(index, len(path) - 1)]
                else:
                    close = 20.0 if ticker == "AAA" else 40.0
                close = close_overrides.get((ticker, index), close)
                open_price = open_overrides.get((ticker, index), close - 0.05)
                high = high_overrides.get((ticker, index), close + 0.2)
                low = min(open_price, close) - 0.2
                volume = volume_overrides.get((ticker, index), 1_000.0)
                if (ticker, index) in zero_volume_bars:
                    volume = 0.0
                if (ticker, index) not in missing_bars:
                    rows.append(
                        {
                            "date": day.isoformat(),
                            "ticker": ticker,
                            "open": open_price,
                            "high": max(high, open_price, close),
                            "low": low,
                            "close": close,
                            "volume": volume,
                            "bar_valid": True,
                        }
                    )

        if membership_events is None:
            membership_events = {ticker: [(0, 1)] for ticker in tickers}
        membership_rows = [
            {
                "effective_date": dates[index].isoformat(),
                "ticker": ticker,
                "member": member,
            }
            for ticker, events in membership_events.items()
            for index, member in events
        ]
        return {
            "bars": pd.DataFrame(rows),
            "membership": pd.DataFrame(membership_rows),
            "identity_map": identity_map or [],
            "sessions": tuple(day.isoformat() for day in dates),
            "input_hashes": {},
            "metadata": {
                "data_cutoff": dates[-1].isoformat(),
                "non_tradable_reference_symbols": ("IWM", "QQQ", "SPY"),
            },
            "coverage_warnings": {"invalid_ohlcv_rows": 0, "zero_volume_rows": 0},
        }

    return create_market
