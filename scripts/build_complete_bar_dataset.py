"""Build a retrospective complete-bar subset from an existing PIT bundle."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from core.price_volume_research import IDENTITY_COLUMNS, _bar_validity

DEFAULT_END_DATE = "2025-12-31"
REFERENCE_SYMBOLS = ("IWM", "QQQ", "SPY")
SOURCE_REQUIRED_FILES = (
    "pit_bundle.sqlite3",
    "bundle_manifest.json",
    "prices_provenance.json",
    "pit_price_identity_map.csv",
    "prices.csv",
)
PRICE_COLUMNS = ("open", "high", "low", "close", "volume")
PRICE_CSV_COLUMNS = ("trade_date", "ticker", *PRICE_COLUMNS)
DECISION_COLUMNS = (
    "ticker",
    "retained",
    "first_failure_date",
    "first_failure_reason",
    "required_sessions",
    "observed_required_sessions",
    "price_rows",
)
SUBSET_RULE = (
    "For each tradable membership ticker, require exactly one finite structurally valid OHLCV "
    "bar on every SPY session from the first available source session through 2025-12-31. "
    "Exclude the entire ticker on its first missing, duplicated, non-finite/non-numeric, or "
    "structurally invalid required session. Zero volume is valid. Keep SPY, QQQ, and IWM as "
    "reference symbols and require their complete valid coverage."
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return value


def _hash_source_files(source_root: Path) -> dict[str, str]:
    return {
        path.name: _sha256_file(path)
        for path in sorted(source_root.iterdir())
        if path.is_file()
    }


def _validate_source_hashes(
    source_root: Path,
    source_hashes: dict[str, str],
    manifest: dict[str, Any],
    metadata: dict[str, str],
) -> None:
    missing = [name for name in SOURCE_REQUIRED_FILES if name not in source_hashes]
    if missing:
        raise FileNotFoundError(f"source bundle is missing required file(s): {', '.join(missing)}")

    expected_bundle = manifest.get("bundle_sha256")
    if not isinstance(expected_bundle, str) or expected_bundle.lower() != source_hashes[
        "pit_bundle.sqlite3"
    ]:
        raise ValueError("source manifest database hash does not match the source bundle")

    manifest_metadata = manifest.get("metadata", {})
    if not isinstance(manifest_metadata, dict):
        manifest_metadata = {}
    for label, filename, metadata_key, manifest_key in (
        (
            "source provenance",
            "prices_provenance.json",
            "prices_provenance_sha256",
            "prices_provenance_sha256",
        ),
        (
            "source identity map",
            "pit_price_identity_map.csv",
            "price_identity_map_sha256",
            "price_identity_map_sha256",
        ),
    ):
        expected = manifest_metadata.get(manifest_key, metadata.get(metadata_key))
        if not isinstance(expected, str) or expected.lower() != source_hashes[filename]:
            raise ValueError(f"source manifest {label} hash does not match the source file")

    references = manifest.get("non_tradable_reference_symbols")
    if not isinstance(references, list) or set(references) != set(REFERENCE_SYMBOLS):
        raise ValueError("source manifest must declare exactly SPY, QQQ, and IWM as references")

    resolved = source_root.resolve(strict=True)
    if not resolved.is_dir():
        raise NotADirectoryError(source_root)


def _invalid_reason(row: pd.Series) -> str:
    for field in PRICE_COLUMNS:
        try:
            value = float(pd.to_numeric(row[field], errors="coerce"))
        except (TypeError, ValueError, OverflowError):
            return "non_finite_or_non_numeric_ohlcv"
        if not math.isfinite(value):
            return "non_finite_or_non_numeric_ohlcv"
    return "structurally_invalid_bar"


def classify_tradable_tickers(
    prices: pd.DataFrame,
    *,
    sessions: Iterable[str],
    tradable_tickers: Iterable[str],
) -> dict[str, Any]:
    """Classify tickers by their first required-session coverage or validity failure."""
    required_sessions = tuple(sorted(str(day) for day in sessions))
    if not required_sessions or len(required_sessions) != len(set(required_sessions)):
        raise ValueError("required SPY sessions must be a non-empty unique sequence")
    required_columns = {"date", "ticker", *PRICE_COLUMNS}
    if not required_columns.issubset(prices.columns):
        raise ValueError("price frame is missing one or more date, ticker, or OHLCV columns")
    if prices[["date", "ticker"]].isna().any().any():
        raise ValueError("price date and ticker keys cannot be missing")

    bars = prices.reset_index(drop=True)
    validity = _bar_validity(bars).tolist()
    rows_by_ticker_and_day: dict[str, dict[str, list[int]]] = defaultdict(
        lambda: defaultdict(list)
    )
    row_counts: dict[str, int] = defaultdict(int)
    for row_index, (day, ticker) in enumerate(
        bars[["date", "ticker"]].itertuples(index=False, name=None)
    ):
        normalized_ticker = str(ticker)
        rows_by_ticker_and_day[normalized_ticker][str(day)].append(row_index)
        row_counts[normalized_ticker] += 1

    decisions: list[dict[str, Any]] = []
    for ticker in sorted(set(str(symbol) for symbol in tradable_tickers)):
        ticker_rows = rows_by_ticker_and_day.get(ticker, {})
        failure_date: str | None = None
        failure_reason: str | None = None
        observed_sessions = 0
        for day in required_sessions:
            matching_rows = ticker_rows.get(day, [])
            if not matching_rows:
                failure_date, failure_reason = day, "missing_bar"
                break
            observed_sessions += 1
            if len(matching_rows) != 1:
                failure_date, failure_reason = day, "duplicate_bar"
                break
            row_index = matching_rows[0]
            if not validity[row_index]:
                failure_date = day
                failure_reason = _invalid_reason(bars.iloc[row_index])
                break

        decisions.append(
            {
                "ticker": ticker,
                "retained": failure_date is None,
                "first_failure_date": failure_date,
                "first_failure_reason": failure_reason,
                "required_sessions": len(required_sessions),
                "observed_required_sessions": observed_sessions,
                "price_rows": row_counts.get(ticker, 0),
            }
        )

    return {
        "retained_tickers": [row["ticker"] for row in decisions if row["retained"]],
        "excluded": [row for row in decisions if not row["retained"]],
        "decisions": decisions,
    }


def _verify_reference_coverage(
    prices: pd.DataFrame, sessions: tuple[str, ...]
) -> None:
    results = classify_tradable_tickers(
        prices, sessions=sessions, tradable_tickers=REFERENCE_SYMBOLS
    )
    if results["excluded"]:
        first = results["excluded"][0]
        raise ValueError(
            "reference coverage failed: "
            f"{first['ticker']} {first['first_failure_date']} {first['first_failure_reason']}"
        )


def _load_source(source_root: Path, end_date: str) -> tuple[
    pd.DataFrame, list[tuple[str, str, int]], dict[str, str], dict[str, Any], dict[str, Any], tuple[str, ...]
]:
    source_hashes = _hash_source_files(source_root)
    manifest = _read_json(source_root / "bundle_manifest.json")
    provenance = _read_json(source_root / "prices_provenance.json")

    database_uri = f"{(source_root / 'pit_bundle.sqlite3').resolve().as_uri()}?mode=ro"
    connection = sqlite3.connect(database_uri, uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        metadata = dict(connection.execute("SELECT key, value FROM dataset_metadata"))
        _validate_source_hashes(source_root, source_hashes, manifest, metadata)
        source_cutoff = str(metadata.get("data_cutoff", manifest.get("data_cutoff", "")))
        if source_cutoff != end_date:
            raise ValueError(
                f"source cutoff {source_cutoff!r} does not match required cutoff {end_date!r}"
            )

        prices = pd.read_sql_query(
            "SELECT trade_date AS date, ticker, open, high, low, close, volume "
            "FROM price ORDER BY trade_date, ticker",
            connection,
        )
        sessions = tuple(
            row[0]
            for row in connection.execute(
                "SELECT trade_date FROM price WHERE ticker='SPY' AND trade_date <= ? "
                "GROUP BY trade_date ORDER BY trade_date",
                (end_date,),
            )
        )
        membership = [
            (str(day), str(ticker), int(member))
            for day, ticker, member in connection.execute(
                "SELECT effective_date, ticker, member FROM membership "
                "ORDER BY effective_date, ticker"
            )
        ]
    finally:
        connection.close()

    if not sessions or sessions[-1] != end_date:
        raise ValueError(f"SPY session calendar does not extend through {end_date}")
    _verify_reference_coverage(prices, sessions)
    return prices, membership, metadata, manifest, provenance, sessions


def _filtered_identity_rows(source_path: Path, allowed_tickers: set[str]) -> list[dict[str, str]]:
    with source_path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != IDENTITY_COLUMNS:
            raise ValueError("source price identity map has an unexpected header")
        rows = list(reader)

    relevant_chains = {
        row.get("chain_id", "")
        for row in rows
        if allowed_tickers.intersection(
            {
                row.get("canonical_ticker", ""),
                row.get("provider_symbol", ""),
                row.get("warmup_predecessor", ""),
            }
        )
        and row.get("chain_id", "")
    }
    return [
        row
        for row in rows
        if row.get("chain_id", "") in relevant_chains
        or bool(
            allowed_tickers.intersection(
                {
                    row.get("canonical_ticker", ""),
                    row.get("provider_symbol", ""),
                    row.get("warmup_predecessor", ""),
                }
            )
        )
    ]


def _write_identity_map(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=IDENTITY_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _write_decisions(path: Path, decisions: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=DECISION_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(decisions)


def _remove_excluded_symbols(database_path: Path, excluded: list[str]) -> None:
    connection = sqlite3.connect(database_path)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        with connection:
            for ticker in excluded:
                connection.execute("DELETE FROM price WHERE ticker=?", (ticker,))
                connection.execute("DELETE FROM membership WHERE ticker=?", (ticker,))
    finally:
        connection.close()


def _write_price_export(database_path: Path, csv_path: Path) -> int:
    connection = sqlite3.connect(f"file:{database_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        cursor = connection.execute(
            "SELECT trade_date, ticker, open, high, low, close, volume "
            "FROM price ORDER BY trade_date, ticker"
        )
        with csv_path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(PRICE_CSV_COLUMNS)
            count = 0
            for row in cursor:
                writer.writerow(row)
                count += 1
        return count
    finally:
        connection.close()


def _membership_session_counts(
    membership: list[tuple[str, str, int]], sessions: tuple[str, ...], evaluation_start: str
) -> tuple[int, int]:
    events: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for day, ticker, member in membership:
        events[ticker].append((day, member))
    for ticker_events in events.values():
        ticker_events.sort()

    active: dict[str, bool] = {}
    cursors = {ticker: 0 for ticker in events}
    counts: list[int] = []
    for day in sessions:
        for ticker, ticker_events in events.items():
            cursor = cursors[ticker]
            while cursor < len(ticker_events) and ticker_events[cursor][0] <= day:
                active[ticker] = bool(ticker_events[cursor][1])
                cursor += 1
            cursors[ticker] = cursor
        if day >= evaluation_start:
            counts.append(sum(active.values()))
    return (min(counts), max(counts)) if counts else (0, 0)


def _coverage(
    database_path: Path,
    original_manifest: dict[str, Any],
    sessions: tuple[str, ...],
    evaluation_start: str,
) -> tuple[dict[str, Any], int, int, int]:
    connection = sqlite3.connect(f"file:{database_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        price_rows, price_symbols, first_price, last_price = connection.execute(
            "SELECT COUNT(*), COUNT(DISTINCT ticker), MIN(trade_date), MAX(trade_date) FROM price"
        ).fetchone()
        membership_rows, membership_symbols, first_member, last_member = connection.execute(
            "SELECT COUNT(*), COUNT(DISTINCT ticker), MIN(effective_date), MAX(effective_date) "
            "FROM membership"
        ).fetchone()
        membership = [
            (str(day), str(ticker), int(member))
            for day, ticker, member in connection.execute(
                "SELECT effective_date, ticker, member FROM membership "
                "ORDER BY effective_date, ticker"
            )
        ]
        references: dict[str, dict[str, Any]] = {}
        for ticker in REFERENCE_SYMBOLS:
            count, first_date, last_date, unique_dates = connection.execute(
                "SELECT COUNT(*), MIN(trade_date), MAX(trade_date), COUNT(DISTINCT trade_date) "
                "FROM price WHERE ticker=?",
                (ticker,),
            ).fetchone()
            references[ticker] = {
                "first_date": first_date,
                "last_date": last_date,
                "session_count": unique_dates,
                "rows": count,
            }
    finally:
        connection.close()

    minimum_members, maximum_members = _membership_session_counts(
        membership, sessions, evaluation_start
    )
    original_coverage = original_manifest.get("coverage", {})
    coverage = dict(original_coverage) if isinstance(original_coverage, dict) else {}
    coverage["price"] = {
        "first_date": first_price,
        "last_date": last_price,
        "rows": price_rows,
        "symbols": price_symbols,
    }
    membership_coverage = dict(coverage.get("membership", {}))
    membership_coverage.update(
        {
            "events": membership_rows,
            "symbols": membership_symbols,
            "first_effective_date": first_member,
            "last_effective_date": last_member,
            "evaluation_session_min_members": minimum_members,
            "evaluation_session_max_members": maximum_members,
        }
    )
    coverage["membership"] = membership_coverage
    coverage["references"] = references
    return coverage, int(price_rows), int(price_symbols), int(membership_rows)


def _set_metadata(database_path: Path, entries: dict[str, str]) -> None:
    connection = sqlite3.connect(database_path)
    try:
        with connection:
            connection.executemany(
                "INSERT INTO dataset_metadata (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                entries.items(),
            )
    finally:
        connection.close()


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def build_dataset(
    source_root: Path,
    output_root: Path,
    *,
    end_date: str = DEFAULT_END_DATE,
) -> dict[str, Any]:
    """Write a new complete-bar subset bundle without modifying its source."""
    source_root = Path(source_root).expanduser().resolve(strict=True)
    output_root = Path(output_root).expanduser().resolve()
    if not source_root.is_dir():
        raise NotADirectoryError(source_root)
    try:
        output_root.relative_to(source_root)
    except ValueError:
        pass
    else:
        raise ValueError("derived output must be outside the source bundle directory")
    if output_root.exists() or output_root.is_symlink():
        raise FileExistsError(f"refusing to overwrite existing output directory: {output_root}")

    prices, membership, metadata, original_manifest, original_provenance, sessions = _load_source(
        source_root, end_date
    )
    tradable_tickers = sorted({ticker for _, ticker, _ in membership})
    if set(tradable_tickers).intersection(REFERENCE_SYMBOLS):
        raise ValueError("reference symbols must not appear in tradable membership")
    priced_tickers = set(prices["ticker"].astype(str))
    unexpected_tickers = priced_tickers.difference(set(tradable_tickers), REFERENCE_SYMBOLS)
    if unexpected_tickers:
        raise ValueError(
            "source has price symbols that are neither membership tickers nor declared references: "
            + ", ".join(sorted(unexpected_tickers))
        )

    classification = classify_tradable_tickers(
        prices, sessions=sessions, tradable_tickers=tradable_tickers
    )
    retained = set(classification["retained_tickers"])
    excluded_rows = classification["excluded"]
    excluded = [row["ticker"] for row in excluded_rows]
    decisions = classification["decisions"]
    builder_hash = _sha256_file(Path(__file__).resolve())
    source_hashes = _hash_source_files(source_root)
    evaluation_start = str(metadata.get("evaluation_start", original_manifest.get("evaluation_start", "")))
    retained_symbols = retained.union(REFERENCE_SYMBOLS)

    output_root.parent.mkdir(parents=True, exist_ok=True)
    temporary_root = Path(
        tempfile.mkdtemp(prefix=f".{output_root.name}.tmp-", dir=output_root.parent)
    )
    try:
        shutil.copy2(source_root / "pit_bundle.sqlite3", temporary_root / "pit_bundle.sqlite3")
        database_path = temporary_root / "pit_bundle.sqlite3"
        _remove_excluded_symbols(database_path, excluded)

        identity_rows = _filtered_identity_rows(
            source_root / "pit_price_identity_map.csv", retained_symbols
        )
        _write_identity_map(temporary_root / "pit_price_identity_map.csv", identity_rows)
        _write_decisions(temporary_root / "complete_bar_ticker_decisions.csv", decisions)
        exported_rows = _write_price_export(database_path, temporary_root / "prices.csv")

        coverage, price_rows, price_symbols, membership_events = _coverage(
            database_path, original_manifest, sessions, evaluation_start
        )
        if exported_rows != price_rows:
            raise RuntimeError("derived price export row count does not match the SQLite price table")
        for symbol in REFERENCE_SYMBOLS:
            if coverage["references"][symbol]["session_count"] != len(sessions):
                raise RuntimeError(f"derived reference {symbol} no longer matches the SPY session calendar")

        derived_pre_provenance = {
            name: _sha256_file(temporary_root / name)
            for name in (
                "pit_price_identity_map.csv",
                "prices.csv",
                "complete_bar_ticker_decisions.csv",
            )
        }
        exclusions = [
            {
                "ticker": row["ticker"],
                "first_failure_date": row["first_failure_date"],
                "first_failure_reason": row["first_failure_reason"],
            }
            for row in excluded_rows
        ]
        source_provenance = dict(original_provenance)
        provenance = dict(original_provenance)
        provenance.update(
            {
                "price_row_count": price_rows,
                "source_provenance": source_provenance,
                "complete_bar_subset": {
                    "rule": SUBSET_RULE,
                    "session_start": sessions[0],
                    "session_end": sessions[-1],
                    "session_count": len(sessions),
                    "retained_tradable_count": len(retained),
                    "excluded_tradable_count": len(excluded),
                    "reference_symbols": list(REFERENCE_SYMBOLS),
                    "exclusions": exclusions,
                    "source_file_sha256": source_hashes,
                    "builder_code_sha256": builder_hash,
                    "derived_file_sha256": derived_pre_provenance,
                    "selection_basis": "bar availability and evaluator structural validity only",
                },
            }
        )
        _write_json(temporary_root / "prices_provenance.json", provenance)
        provenance_hash = _sha256_file(temporary_root / "prices_provenance.json")
        identity_hash = _sha256_file(temporary_root / "pit_price_identity_map.csv")
        decisions_hash = _sha256_file(temporary_root / "complete_bar_ticker_decisions.csv")
        prices_export_hash = _sha256_file(temporary_root / "prices.csv")
        metadata_updates = {
            "bundle_kind": "price_volume_complete_bar_subset_v1",
            "prices_provenance_sha256": provenance_hash,
            "price_identity_map_sha256": identity_hash,
            "complete_bar_subset_version": "1",
            "complete_bar_subset_rule": SUBSET_RULE,
            "complete_bar_subset_session_start": sessions[0],
            "complete_bar_subset_session_end": sessions[-1],
            "complete_bar_subset_session_count": str(len(sessions)),
            "complete_bar_subset_retained_tradable_count": str(len(retained)),
            "complete_bar_subset_excluded_tradable_count": str(len(excluded)),
            "complete_bar_subset_builder_sha256": builder_hash,
            "complete_bar_subset_source_bundle_sha256": source_hashes["pit_bundle.sqlite3"],
            "complete_bar_subset_decisions_sha256": decisions_hash,
            "prices_export_sha256": prices_export_hash,
        }
        _set_metadata(database_path, metadata_updates)
        database_hash = _sha256_file(database_path)

        manifest = dict(original_manifest)
        manifest_metadata = dict(original_manifest.get("metadata", {}))
        manifest_metadata.update(metadata_updates)
        manifest_metadata.update(
            {
                "bundle_kind": "price_volume_complete_bar_subset_v1",
                "prices_provenance_sha256": provenance_hash,
                "price_identity_map_sha256": identity_hash,
            }
        )
        derived_file_hashes = {
            "pit_bundle.sqlite3": database_hash,
            "prices_provenance.json": provenance_hash,
            "pit_price_identity_map.csv": identity_hash,
            "prices.csv": prices_export_hash,
            "complete_bar_ticker_decisions.csv": decisions_hash,
        }
        manifest.update(
            {
                "bundle_sha256": database_hash,
                "symbols": price_symbols,
                "membership_events": membership_events,
                "metadata": manifest_metadata,
                "coverage": coverage,
                "complete_bar_subset": {
                    "version": 1,
                    "rule": SUBSET_RULE,
                    "session_start": sessions[0],
                    "session_end": sessions[-1],
                    "session_count": len(sessions),
                    "retained_tradable_count": len(retained),
                    "excluded_tradable_count": len(excluded),
                    "reference_symbols": list(REFERENCE_SYMBOLS),
                    "exclusions": exclusions,
                    "source_file_sha256": source_hashes,
                    "derived_file_sha256": derived_file_hashes,
                    "builder_code_sha256": builder_hash,
                    "selection_basis": "bar availability and evaluator structural validity only",
                },
            }
        )
        _write_json(temporary_root / "bundle_manifest.json", manifest)
        manifest_hash = _sha256_file(temporary_root / "bundle_manifest.json")

        receipt = {
            "format": "complete_bar_dataset_build_receipt_v1",
            "source_root": str(source_root),
            "source_file_sha256": source_hashes,
            "rule": SUBSET_RULE,
            "session_start": sessions[0],
            "session_end": sessions[-1],
            "session_count": len(sessions),
            "retained_tradable_count": len(retained),
            "excluded_tradable_count": len(excluded),
            "retained_tradable_tickers": sorted(retained),
            "exclusions": exclusions,
            "builder_code_path": str(Path(__file__).resolve()),
            "builder_code_sha256": builder_hash,
            "derived_file_sha256": {**derived_file_hashes, "bundle_manifest.json": manifest_hash},
        }
        _write_json(temporary_root / "complete_bar_build_receipt.json", receipt)
        if _hash_source_files(source_root) != source_hashes:
            raise RuntimeError("source bundle changed during derivation; refusing to publish output")
        if output_root.exists() or output_root.is_symlink():
            raise FileExistsError(f"refusing to overwrite existing output directory: {output_root}")
        os.replace(temporary_root, output_root)
    except BaseException:
        if temporary_root.exists():
            shutil.rmtree(temporary_root)
        raise

    return {
        **receipt,
        "output_root": str(output_root),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="read-only source PIT bundle")
    parser.add_argument("--output", type=Path, required=True, help="new derived output directory")
    args = parser.parse_args(argv)
    result = build_dataset(args.source, args.output)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
