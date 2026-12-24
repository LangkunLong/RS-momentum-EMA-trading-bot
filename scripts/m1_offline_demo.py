"""Exercise both M1 stages with repeatable synthetic prices and a scripted researcher."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pandas as pd

from core.price_volume_agents import (
    BASELINE_AGENT,
    PANEL_RANGES,
    CampaignJournal,
    agent_hash,
    audit_campaign,
    canonical_json_bytes,
    file_hash,
    policy_hash,
    run_campaign,
)
from core.price_volume_research import IDENTITY_COLUMNS, PolicySpec, prepare_research_prefix


def write_fixture(root: Path, *, chained_task: bool = False, ema_task: bool = False) -> None:
    root.mkdir()
    end = PANEL_RANGES["audit"][1]
    dates = pd.bdate_range("2020-01-02", end)
    rows = []
    for index, day in enumerate(dates):
        period = index % 60
        aaa = [110, 112, 112, 112, 112, 112, 108, 107, 106, 105, 97][period - 40] if 40 <= period <= 50 else (
            98 if period > 50 else 100
        )
        spy = 100 + 0.025 * index + 0.12 * (index % 280 if index % 280 <= 180 else 280 - index % 280)
        aaa_volume = 3_000 if period == 40 else 1_000
        if chained_task and index // 60 % 2:
            # A lower-volume breakout temporarily reverses and then recovers.
            # The early exit catches the reversal before the recovery.
            aaa_prices = {
                40: 104, 41: 106, 42: 106, 43: 106, 44: 106, 45: 106,
                46: 103, 47: 80, 48: 108, 49: 108, 50: 108, 51: 108,
                52: 108, 53: 108, 54: 108, 55: 108, 56: 108, 57: 100, 58: 108,
            }
            aaa = aaa_prices.get(period, 100)
            aaa_volume = 1_650 if period == 40 else 1_000
        if ema_task and index // 60 % 2:
            # Put a higher close in the breakout lookback without enough volume to enter.
            if period == 25:
                aaa = 120
            if period == 40:
                aaa_volume = 1_650
        for ticker, price, volume in (
            ("AAA", aaa, aaa_volume),
            ("SPY", spy, 1_000),
        ):
            rows.append((day.date().isoformat(), ticker, price, price + 0.1, price - 0.1, price, volume))
    database = root / "pit_bundle.sqlite3"
    with closing(sqlite3.connect(database)) as connection:
        connection.executescript(
            "CREATE TABLE price (trade_date TEXT, ticker TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL);"
            "CREATE TABLE membership (effective_date TEXT, ticker TEXT, member INTEGER);"
            "CREATE TABLE dataset_metadata (key TEXT PRIMARY KEY, value TEXT);"
        )
        connection.executemany("INSERT INTO price VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        connection.execute("INSERT INTO membership VALUES ('2020-01-02', 'AAA', 1)")
        connection.executemany("INSERT INTO dataset_metadata VALUES (?, ?)", [
            ("data_cutoff", end), ("bundle_kind", "synthetic_price_volume_test"),
        ])
        connection.commit()
    (root / "prices_provenance.json").write_bytes(canonical_json_bytes({"alpaca_adjustment": "synthetic"}))
    (root / "pit_price_identity_map.csv").write_text(",".join(IDENTITY_COLUMNS) + "\n", encoding="utf-8")
    (root / "bundle_manifest.json").write_bytes(canonical_json_bytes({
        "bundle_sha256": file_hash(database), "data_cutoff": end,
        "non_tradable_reference_symbols": ["SPY"],
    }))


def scripted_worker(agent, request, *, runtime, worker_dir):
    evidence = request["evidence_ids"][:1]
    if request["phase"] == "self_revision":
        first = request["development_receipts"][0]
        output = {
            "parent_agent_hash": agent_hash(agent),
            "instruction": agent["instruction"],
            "research_notes": (
                "Prior volume experiment was rejected. Test shorter exits to limit losses after breakouts."
                if first["hypothesis_outcome"]["verdict"] == "rejected" else
                "Compare earlier exits with P0 using downside and turnover evidence."
            ),
            "evidence_ids": evidence,
            "rationale": f"Development hypothesis verdict was {first['hypothesis_outcome']['verdict']}.",
        }
    else:
        prior = request.get("sequential_feedback")
        prior_verdict = None
        parent = policy_hash(PolicySpec())
        notes = agent["research_notes"]
        changes = {"exit_sessions": 5} if notes else {"volume_multiplier": 2}
        rationale = "Earlier planned exits may avoid price deterioration after a breakout." if notes else (
            "A higher volume requirement may screen out weak breakouts."
        )
        if request["proposal_index"] == 2:
            if prior is None:
                changes = {"exit_sessions": 20} if notes else {"volume_multiplier": 1.75}
            else:
                prior_verdict = prior["hypothesis_outcome"]["verdict"]
                evidence = [prior["evidence_id"]]
                if prior_verdict == "supported":
                    changes = {"exit_sessions": 20}
                    rationale = "The earlier-exit result supports testing the opposite exit variation as a control."
                else:
                    changes = {"exit_sessions": 5}
                    rationale = "The prior change missed the return threshold. Test earlier exits to limit losses."
        output = {
            "parent_policy_hash": parent, "context_sha256": request["context_sha256"],
            "changes": changes, "evidence_ids": evidence,
            "prediction": {
                "rationale": rationale, "metric": "cagr", "direction": "increase",
                "minimum_effect": 0.001, "prior_verdict": prior_verdict,
            },
        }
    return {
        "status": "complete", "response": output,
        "usage": {"input_tokens": 400, "cached_input_tokens": 0, "output_tokens": 100},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    audit_input = output / "synthetic-source"
    research_input = output / "synthetic-pre-audit"
    write_fixture(audit_input)
    prepare_research_prefix(audit_input, research_input, end=PANEL_RANGES["selection"][1])
    results = []
    for name in ("first", "replicate"):
        campaign = output / name
        before = run_campaign(campaign, data_root=research_input, worker=scripted_worker)
        assert before["status"] == "awaiting_audit" and before["audit_decision"] is None
        assert run_campaign(campaign, data_root=research_input, worker=scripted_worker) == before
        report = audit_campaign(campaign, audit_data_root=audit_input, worker=scripted_worker)
        assert report["status"] == "complete"
        assert report["final_agent_hash"] != agent_hash(BASELINE_AGENT)
        assert report["agent_improvement_observed_on_audit"] is False
        journal = CampaignJournal(campaign)
        assert journal.read("agent_frozen")[0]["sequence"] < journal.read("audit_started")[0]["sequence"]
        first, second = report["sequential_proposals"][:2]
        assert first["hypothesis_outcome"]["verdict"] == "rejected"
        assert second["hypothesis_outcome"]["verdict"] == "supported"
        assert second["prediction"]["prior_verdict"] == first["hypothesis_outcome"]["verdict"]
        assert second["used_evidence_ids"] == [first["evidence_id"]]
        results.append(report)
    assert results[0] == results[1]
    print(json.dumps({
        "report": str(output / "first" / "report.json"),
        "independent_replicate_sha256": file_hash(output / "replicate" / "report.json"),
        "dispatches_per_campaign": results[0]["dispatch_count"],
    }, indent=2))


if __name__ == "__main__":
    main()
