from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from core.price_volume_research import load_existing_data


@pytest.fixture
def builder_module():
    script_path = (
        Path(__file__).resolve().parents[1] / "scripts" / "build_complete_bar_dataset.py"
    )
    if not script_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("build_complete_bar_dataset", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _bar(day: str, ticker: str, *, volume: float = 10.0) -> dict[str, object]:
    return {
        "date": day,
        "ticker": ticker,
        "open": 100.0,
        "high": 102.0,
        "low": 99.0,
        "close": 101.0,
        "volume": volume,
    }


def test_filter_keeps_only_complete_structurally_valid_tickers_and_zero_volume(
    builder_module,
):
    assert builder_module is not None, "complete-bar dataset builder has not been added"
    sessions = ("2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07")
    rows = [_bar(day, "AAA", volume=0.0 if day == sessions[1] else 10.0) for day in sessions]
    rows += [_bar(day, "BBB") for day in (sessions[0], sessions[2], sessions[3])]
    rows += [_bar(day, "CCC") for day in sessions]
    rows.append(_bar(sessions[0], "CCC"))
    rows += [_bar(day, "DDD") for day in sessions]
    rows[rows.index(next(row for row in rows if row["ticker"] == "DDD" and row["date"] == sessions[2]))][
        "high"
    ] = 100.0
    rows += [_bar(day, "EEE") for day in sessions]
    next(row for row in rows if row["ticker"] == "EEE" and row["date"] == sessions[1])["open"] = np.nan

    result = builder_module.classify_tradable_tickers(
        pd.DataFrame(rows), sessions=sessions, tradable_tickers=("AAA", "BBB", "CCC", "DDD", "EEE")
    )

    assert result["retained_tickers"] == ["AAA"]
    by_ticker = {row["ticker"]: row for row in result["decisions"]}
    assert by_ticker["AAA"]["first_failure_date"] is None
    assert by_ticker["BBB"]["first_failure_date"] == sessions[1]
    assert by_ticker["BBB"]["first_failure_reason"] == "missing_bar"
    assert by_ticker["CCC"]["first_failure_date"] == sessions[0]
    assert by_ticker["CCC"]["first_failure_reason"] == "duplicate_bar"
    assert by_ticker["DDD"]["first_failure_date"] == sessions[2]
    assert by_ticker["DDD"]["first_failure_reason"] == "structurally_invalid_bar"
    assert by_ticker["EEE"]["first_failure_date"] == sessions[1]
    assert by_ticker["EEE"]["first_failure_reason"] == "non_finite_or_non_numeric_ohlcv"


def _write_source_bundle(root: Path) -> tuple[list[str], list[tuple[object, ...]]]:
    root.mkdir(parents=True)
    sessions = ["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07"]
    rows: list[tuple[object, ...]] = []
    symbols = ("AAA", "BBB", "SPY", "QQQ", "IWM")
    for day_index, day in enumerate(sessions):
        for ticker in symbols:
            if ticker == "BBB" and day == sessions[-1]:
                continue
            rows.append((day, ticker, 100.0 + day_index, 102.0 + day_index, 99.0 + day_index,
                         101.0 + day_index, 0.0 if ticker == "AAA" and day == sessions[1] else 10.0))

    database = root / "pit_bundle.sqlite3"
    connection = sqlite3.connect(database)
    connection.executescript(
        "CREATE TABLE price (trade_date TEXT NOT NULL, ticker TEXT NOT NULL, open REAL NOT NULL, "
        "high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL);"
        "CREATE TABLE membership (effective_date TEXT NOT NULL, ticker TEXT NOT NULL, member INTEGER NOT NULL);"
        "CREATE TABLE dataset_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
    )
    connection.executemany("INSERT INTO price VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    membership = [
        ("2020-01-01", "AAA", 1),
        ("2020-01-06", "AAA", 0),
        ("2020-01-01", "BBB", 1),
        ("2020-01-06", "BBB", 0),
    ]
    connection.executemany("INSERT INTO membership VALUES (?, ?, ?)", membership)
    connection.commit()
    connection.close()

    identity_path = root / "pit_price_identity_map.csv"
    with identity_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=(
                "canonical_ticker", "provider_symbol", "identity_asof", "admitted_start",
                "admitted_end", "chain_id", "continuity_kind", "warmup_predecessor",
                "factor_anchor", "evidence_url",
            ),
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerow({
            "canonical_ticker": "OLD", "provider_symbol": "OLD", "identity_asof": sessions[-1],
            "admitted_start": "2020-01-01", "admitted_end": "2020-01-02", "chain_id": "aaa-chain",
            "continuity_kind": "same_issuer_rename", "warmup_predecessor": "", "factor_anchor": "0",
            "evidence_url": "https://example.test/aaa",
        })
        writer.writerow({
            "canonical_ticker": "AAA", "provider_symbol": "AAA", "identity_asof": sessions[-1],
            "admitted_start": "2020-01-03", "admitted_end": sessions[-1], "chain_id": "aaa-chain",
            "continuity_kind": "same_issuer_rename", "warmup_predecessor": "OLD", "factor_anchor": "1",
            "evidence_url": "https://example.test/aaa",
        })
        writer.writerow({
            "canonical_ticker": "BBB", "provider_symbol": "BBB", "identity_asof": sessions[-1],
            "admitted_start": "2020-01-01", "admitted_end": sessions[-1], "chain_id": "bbb-chain",
            "continuity_kind": "identity_warning", "warmup_predecessor": "", "factor_anchor": "0",
            "evidence_url": "https://example.test/bbb",
        })
    identity_hash = hashlib.sha256(identity_path.read_bytes()).hexdigest()
    provenance = {
        "alpaca_feed": "SIP",
        "alpaca_adjustment": "SPLIT",
        "price_row_count": len(rows),
        "identity_warnings": ["preserve this source warning"],
    }
    provenance_path = root / "prices_provenance.json"
    provenance_path.write_text(json.dumps(provenance, sort_keys=True) + "\n", encoding="utf-8")
    provenance_hash = hashlib.sha256(provenance_path.read_bytes()).hexdigest()
    connection = sqlite3.connect(database)
    connection.executemany(
        "INSERT INTO dataset_metadata VALUES (?, ?)",
        [
            ("bundle_kind", "canslim_pit_v2"),
            ("data_cutoff", sessions[-1]),
            ("evaluation_start", sessions[0]),
            ("warmup_start", "2020-01-01"),
            ("prices_provenance_sha256", provenance_hash),
            ("price_identity_map_sha256", identity_hash),
            ("non_tradable_reference_symbols_json", '["IWM","QQQ","SPY"]'),
            ("source_warning", "keep me"),
        ],
    )
    connection.commit()
    connection.close()

    csv_path = root / "prices.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("date", "ticker", "open", "high", "low", "close", "volume"))
        writer.writerows(rows)
    manifest = {
        "schema_version": "2",
        "bundle_sha256": hashlib.sha256(database.read_bytes()).hexdigest(),
        "symbols": len(symbols),
        "membership_events": len(membership),
        "non_tradable_reference_symbols": ["IWM", "QQQ", "SPY"],
        "evaluation_start": sessions[0],
        "data_cutoff": sessions[-1],
        "metadata": {
            "prices_provenance_sha256": provenance_hash,
            "price_identity_map_sha256": identity_hash,
        },
        "coverage": {
            "price": {"first_date": sessions[0], "last_date": sessions[-1], "rows": len(rows), "symbols": len(symbols)},
            "membership": {"events": len(membership), "symbols": 2},
            "references": {
                symbol: {"first_date": sessions[0], "last_date": sessions[-1], "session_count": len(sessions)}
                for symbol in ("IWM", "QQQ", "SPY")
            },
        },
    }
    (root / "bundle_manifest.json").write_text(json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8")
    (root / "verification-stdout.json").write_text('{"source_fixture":true}\n', encoding="utf-8")
    return sessions, rows


def test_build_preserves_retained_data_membership_identity_and_source_hashes(
    builder_module, tmp_path
):
    assert builder_module is not None, "complete-bar dataset builder has not been added"
    source = tmp_path / "original"
    output = tmp_path / "derived-complete-bars"
    sessions, source_rows = _write_source_bundle(source)
    source_hashes = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in source.iterdir()
        if path.is_file()
    }

    result = builder_module.build_dataset(source, output, end_date=sessions[-1])

    assert result["session_count"] == len(sessions)
    assert result["retained_tradable_count"] == 1
    assert result["excluded_tradable_count"] == 1
    assert result["exclusions"] == [
        {
            "ticker": "BBB",
            "first_failure_date": sessions[-1],
            "first_failure_reason": "missing_bar",
        }
    ]
    assert result["source_file_sha256"] == source_hashes
    assert {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in source.iterdir()
        if path.is_file()
    } == source_hashes

    source_connection = sqlite3.connect(f"file:{source / 'pit_bundle.sqlite3'}?mode=ro", uri=True)
    source_connection.execute("PRAGMA query_only=ON")
    expected_prices = [row for row in source_rows if row[1] in {"AAA", "SPY", "QQQ", "IWM"}]
    expected_membership = source_connection.execute(
        "SELECT effective_date, ticker, member FROM membership WHERE ticker='AAA' ORDER BY effective_date"
    ).fetchall()
    source_connection.close()
    derived_connection = sqlite3.connect(f"file:{output / 'pit_bundle.sqlite3'}?mode=ro", uri=True)
    derived_connection.execute("PRAGMA query_only=ON")
    actual_prices = derived_connection.execute(
        "SELECT trade_date,ticker,open,high,low,close,volume FROM price ORDER BY trade_date,ticker"
    ).fetchall()
    actual_membership = derived_connection.execute(
        "SELECT effective_date,ticker,member FROM membership WHERE ticker='AAA' ORDER BY effective_date"
    ).fetchall()
    assert actual_prices == sorted(expected_prices, key=lambda row: (row[0], row[1]))
    assert actual_membership == expected_membership
    assert derived_connection.execute(
        "SELECT COUNT(*) FROM membership WHERE ticker='BBB'"
    ).fetchone()[0] == 0
    assert derived_connection.execute(
        "SELECT value FROM dataset_metadata WHERE key='source_warning'"
    ).fetchone()[0] == "keep me"
    derived_connection.close()

    with (output / "pit_price_identity_map.csv").open(encoding="utf-8", newline="") as stream:
        identities = list(csv.DictReader(stream))
    assert {row["canonical_ticker"] for row in identities} == {"OLD", "AAA"}
    assert {row["chain_id"] for row in identities} == {"aaa-chain"}
    with (output / "prices.csv").open(encoding="utf-8", newline="") as stream:
        exported = list(csv.DictReader(stream))
    assert {row["ticker"] for row in exported} == {"AAA", "SPY", "QQQ", "IWM"}

    hashes_before_load = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in output.iterdir()
        if path.is_file()
    }
    loaded = load_existing_data(output)
    hashes_after_load = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in output.iterdir()
        if path.is_file()
    }
    assert loaded["sessions"] == tuple(sessions)
    assert set(loaded["bars"]["ticker"]) == {"AAA", "SPY", "QQQ", "IWM"}
    assert hashes_after_load == hashes_before_load

    manifest = json.loads((output / "bundle_manifest.json").read_text(encoding="utf-8"))
    assert manifest["bundle_sha256"] == hashlib.sha256(
        (output / "pit_bundle.sqlite3").read_bytes()
    ).hexdigest()
    receipt = json.loads((output / "complete_bar_build_receipt.json").read_text(encoding="utf-8"))
    assert receipt["derived_file_sha256"]["bundle_manifest.json"] == hashlib.sha256(
        (output / "bundle_manifest.json").read_bytes()
    ).hexdigest()
    with pytest.raises(FileExistsError):
        builder_module.build_dataset(source, output, end_date=sessions[-1])


def test_builder_cli_help_works_when_invoked_outside_repository_root(builder_module, tmp_path):
    assert builder_module is not None, "complete-bar dataset builder has not been added"
    script_path = Path(builder_module.__file__).resolve()
    result = subprocess.run(
        [sys.executable, str(script_path), "--help"],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "read-only source PIT bundle" in result.stdout
