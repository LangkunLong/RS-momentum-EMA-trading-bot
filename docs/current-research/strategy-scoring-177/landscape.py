"""Offline #177 experiment. Run from repository root with PYTHONPATH=."""
from __future__ import annotations

import argparse
import gzip
import io
import itertools
import json
import math
import platform
import sqlite3
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from core.price_volume_agents import canonical_json_bytes, content_hash, file_hash, policy_primitive
from core.price_volume_research import (
    BASE_COST_SCENARIO,
    STRESS_COST_SCENARIO,
    PolicySpec,
    evaluate_policy,
    load_existing_data,
    prepare_research_prefix,
    research_prefix_digest,
    research_utility,
    retrospective_universe,
)
from scripts import m1_offline_demo

PANELS = {
    "2021-h1": ("2021-01-04", "2021-06-30"),
    "2021-h2": ("2021-07-01", "2021-12-31"),
    "2022-h1": ("2022-01-03", "2022-06-30"),
    "2022-h2": ("2022-07-01", "2022-12-30"),
    "m1-development": ("2021-01-04", "2022-12-30"),
}
CUTOFF = "2022-12-30"
SCENARIOS = (BASE_COST_SCENARIO, STRESS_COST_SCENARIO)
BASELINE = PolicySpec()
GUARD_EPS = 1e-12
ROOT = Path(__file__).resolve().parents[3]
_DATA = None
_WINDOW = None


def check_prefix(root, expected_manifest):
    """Confirm the custodian's pin and cutoff before the ordinary loader reads bars."""
    path = root / "bundle_manifest.json"
    if file_hash(path) != expected_manifest:
        raise ValueError("development manifest does not match the supplied SHA-256")
    manifest = json.loads(path.read_bytes())
    if manifest.get("data_cutoff") != CUTOFF or not manifest.get("metadata"):
        raise ValueError("supply the custodian-prepared development prefix ending 2022-12-30")
    with closing(sqlite3.connect((root / "pit_bundle.sqlite3").as_uri() + "?mode=ro", uri=True)) as con:
        con.execute("PRAGMA query_only=ON")
        metadata = dict(con.execute("SELECT key, value FROM dataset_metadata"))
        if (metadata.get("bundle_kind"), metadata.get("data_cutoff")) != (
            "price_volume_chronological_prefix_v1", CUTOFF
        ):
            raise ValueError("database does not declare the required chronological prefix")
        if con.execute("SELECT 1 FROM price WHERE trade_date > ? LIMIT 1", (CUTOFF,)).fetchone():
            raise ValueError("price table extends beyond the development cutoff")
        if con.execute("SELECT 1 FROM membership WHERE effective_date > ? LIMIT 1", (CUTOFF,)).fetchone():
            raise ValueError("membership table extends beyond the development cutoff")


def initialize(data, window):
    global _DATA, _WINDOW
    _DATA, _WINDOW = data, window


def run_policy(policy):
    start, end = _WINDOW
    return {
        scenario.scenario_id: evaluate_policy(_DATA, policy, start=start, end=end, friction_scenario=scenario)
        for scenario in SCENARIOS
    }


def distance(policy):
    return sum(value != getattr(BASELINE, field) for field, value in policy_primitive(policy).items())


def receipt_metrics(receipt):
    if receipt["status"] != "complete":
        return {"status": receipt["status"], "reason": receipt["incomplete_reason"]}
    m = receipt["metrics"]
    equity = np.array([m["initial_equity"], *(row["equity"] for row in receipt["daily_equity"])])
    returns = equity[1:] / equity[:-1] - 1
    losses = np.sort(-returns)[::-1]
    mass = len(returns) * 0.05
    whole = math.floor(mass)
    tail = (float(losses[:whole].sum()) + (mass - whole) * float(losses[whole])) / mass
    return {
        "status": "complete",
        **{k: m[k] for k in ("cagr", "total_return", "max_drawdown", "closed_trade_count", "mean_exposure", "turnover")},
        "friction_usd": sum(m["friction_costs"].values()),
        "downside_deviation_daily": float(np.sqrt(np.mean(np.minimum(returns, 0) ** 2))),
        "expected_shortfall_95_daily_loss": tail,
        "tail_session_mass": mass,
        "open_position_count": len(m["open_positions"]),
        "sessions": len(returns),
    }


def score(reference, candidate):
    m1 = research_utility(reference, candidate)
    if not m1["comparable"]:
        return {"m1": None, "status": "noncomparable", "incomplete_scenarios": m1["incomplete_scenarios"]}
    comparisons = m1["scenarios"]
    gains = {s: v["cagr_gain"] for s, v in comparisons.items()}
    deltas = {s: v["candidate_max_drawdown"] - v["reference_max_drawdown"] for s, v in comparisons.items()}
    signed = min(gains.values())
    inactive = [s for s, v in comparisons.items() if v["candidate_closed_trade_count"] < 1]
    violations = [
        s for s, v in comparisons.items()
        if v["candidate_max_drawdown"] > v["reference_max_drawdown"] + GUARD_EPS
    ]
    excess = max((deltas[s] for s in violations), default=0.0)
    status = "inactive" if inactive else ("active_infeasible" if violations else "active_feasible")
    return {
        "m1": m1["utility"],
        "status": status,
        "gains": gains,
        "drawdown_deltas": deltas,
        "inactive_scenarios": inactive,
        "drawdown_violations": violations,
        "worst_gain_scenarios": [s for s, value in gains.items() if value == signed],
        "no_gain_scenarios": [s for s, value in gains.items() if value <= 0],
        "signed_gain": signed,
        "max_guard_excess": excess,
        "max_drawdown_delta": max(deltas.values()),
        "feasibility_key": [0, 0.0, 0.0] if inactive else ([1, -excess, signed] if violations else [2, 0.0, signed]),
        "penalties": {str(weight): signed - weight * excess for weight in (0.5, 1.0, 2.0)} if not inactive else {},
    }


def outcome_hash(receipts):
    return content_hash({
        scenario: {k: v for k, v in receipt.items() if k in {
            "status", "incomplete_date", "incomplete_reason", "metrics", "daily_equity", "fills", "open_positions"
        }}
        for scenario, receipt in receipts.items()
    })


def row_for(policy, receipts, reference):
    return {
        "policy": policy_primitive(policy),
        "distance_from_p0": distance(policy),
        "receipt_sha256": {scenario: content_hash(r) for scenario, r in receipts.items()},
        "outcome_sha256": outcome_hash(receipts),
        "scenario_metrics": {scenario: receipt_metrics(r) for scenario, r in receipts.items()},
        "scores": score(reference, receipts),
    }


def distribution(values):
    if not values:
        return None
    return {
        "count": len(values),
        "unique": len(set(values)),
        "min_q25_median_q75_max": [float(x) for x in np.quantile(values, [0, 0.25, 0.5, 0.75, 1])],
    }


def frontier(rows):
    points = [(r["scores"]["signed_gain"], -r["scores"]["max_drawdown_delta"]) for r in rows]
    return [
        r["policy"] for r, point in zip(rows, points, strict=True)
        if not any(other != point and all(a >= b for a, b in zip(other, point, strict=True)) for other in points)
    ]


def leaders(rows, value):
    if not rows:
        return None
    best = max(value(row["scores"]) for row in rows)
    winners = [row for row in rows if value(row["scores"]) == best]
    return {
        "score": best,
        "tie_count": len(winners),
        "representative": winners[0]["policy"],
        "status_counts": dict(sorted(Counter(row["scores"]["status"] for row in winners).items())),
    }


def summarize(rows):
    comparable = [r for r in rows if r["scores"]["m1"] is not None]
    zeros = [r for r in comparable if r["scores"]["m1"] == 0]
    active = [r for r in comparable if r["scores"]["status"] != "inactive"]
    status = Counter(r["scores"]["status"] for r in rows)
    return {
        "status_counts": dict(sorted(status.items())),
        "m1_zero": len(zeros),
        "m1_positive": len(comparable) - len(zeros),
        "zero_distinct_outcomes": len({r["outcome_sha256"] for r in zeros}),
        "zero_unique_signed_gain": len({r["scores"]["signed_gain"] for r in zeros}),
        "zero_reasons_overlap": [
            {"inactive": inactive, "drawdown": drawdown, "nonpositive_gain": no_gain, "count": count}
            for (inactive, drawdown, no_gain), count in sorted(Counter(
                (bool(s["inactive_scenarios"]), bool(s["drawdown_violations"]), bool(s["no_gain_scenarios"]))
                for s in (r["scores"] for r in zeros)
            ).items())
        ],
        "scenario_counts": {
            field: dict(sorted(Counter(s for row in comparable for s in row["scores"][field]).items()))
            for field in ("inactive_scenarios", "drawdown_violations", "worst_gain_scenarios", "no_gain_scenarios")
        },
        "m1_distribution": distribution([r["scores"]["m1"] for r in comparable]),
        "signed_gain_distribution": distribution([r["scores"]["signed_gain"] for r in comparable]),
        "feasibility_unique_keys": len({tuple(r["scores"]["feasibility_key"]) for r in comparable}),
        "ranking_leaders": {
            "m1": leaders(comparable, lambda s: s["m1"]),
            "signed_gain_active_only": leaders(active, lambda s: s["signed_gain"]),
            "feasibility": leaders(comparable, lambda s: s["feasibility_key"]),
            **{f"penalty_{w}_active_only": leaders(active, lambda s, w=w: s["penalties"][str(w)])
               for w in (0.5, 1.0, 2.0)},
        },
        "penalty_distributions_active_only": {
            str(w): distribution([r["scores"]["penalties"][str(w)] for r in active]) for w in (0.5, 1.0, 2.0)
        },
        "pareto_policies_active_only": frontier(active),
    }


def load_replay(reuse, panel, data):
    if reuse is None:
        return {}, None
    summary = json.loads((reuse / "summary.json").read_bytes())
    prior = summary["panels"][panel]
    if prior["window"] != list(PANELS[panel]) or prior["input_hashes"] != data["input_hashes"]:
        raise ValueError(f"{panel} replay uses different dates or market input")
    if prior["prefix_sha256"] != research_prefix_digest(data, PANELS[panel][1]):
        raise ValueError(f"{panel} replay uses different market observations")
    for name in ("core/backtest_fills.py", "core/price_volume_research.py", "core/price_volume_agents.py"):
        if summary["source_sha256"][name] != file_hash(ROOT / name):
            raise ValueError(f"{panel} replay uses different evaluator source")
    for name, version in (("python", platform.python_version()), ("pandas", pd.__version__),
                          ("numpy", np.__version__), ("sqlite", sqlite3.sqlite_version)):
        if summary["runtime"][name] != version:
            raise ValueError(f"{panel} replay uses a different {name} version")
    path = reuse / f"{panel}.receipts.jsonl.gz"
    digest = file_hash(path)
    if digest != prior["receipts_file_sha256"]:
        raise ValueError(f"{panel} replay receipts do not match the recorded digest")
    stored = {}
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            trial = json.loads(line)
            key = PolicySpec(**trial["policy"])
            receipts = trial["receipts"]
            if key in stored or set(receipts) != {s.scenario_id for s in SCENARIOS}:
                raise ValueError(f"{panel} replay contains duplicate or missing scenarios")
            for scenario in SCENARIOS:
                receipt = receipts[scenario.scenario_id]
                if (
                    receipt["policy"] != policy_primitive(key)
                    or [receipt["start"], receipt["end"]] != prior["window"]
                    or receipt["input_hashes"] != data["input_hashes"]
                    or receipt["scenario"]["scenario_id"] != scenario.scenario_id
                    or any(receipt["scenario"][field] != getattr(scenario, field)
                           for field in ("half_spread_bps", "market_impact_bps", "commission_bps"))
                ):
                    raise ValueError(f"{panel} replay receipt identity does not match")
            stored[key] = receipts
    return stored, digest


def evaluate_panel(panel, data, policies, jobs, output, reuse):
    window = PANELS[panel]
    initialize(data, window)
    replay, replay_digest = load_replay(reuse, panel, data)
    reference = replay[BASELINE] if BASELINE in replay else run_policy(BASELINE)
    remaining = [policy for policy in policies if policy not in replay]
    pool = ProcessPoolExecutor(max_workers=jobs, initializer=initialize, initargs=(data, window)) if jobs > 1 else None
    path = output / f"{panel}.receipts.jsonl.gz"
    rows = []
    try:
        evaluated = pool.map(run_policy, remaining) if pool else map(run_policy, remaining)
        ordered = (replay[policy] if policy in replay else next(evaluated) for policy in policies)
        with path.open("xb") as file, gzip.GzipFile(filename="", mode="wb", fileobj=file, mtime=0) as gz:
            with io.BufferedWriter(gz) as sink:
                for policy, receipts in itertools.chain([(BASELINE, reference)], zip(policies, ordered, strict=True)):
                    sink.write(canonical_json_bytes({"policy": policy_primitive(policy), "receipts": receipts}))
                    rows.append(row_for(policy, receipts, reference))
    finally:
        if pool:
            pool.shutdown(cancel_futures=True)
    index_path = output / f"{panel}.scores.json"
    index_path.write_bytes(canonical_json_bytes(rows))
    return {
        "window": window,
        "input_hashes": data["input_hashes"],
        "prefix_sha256": research_prefix_digest(data, window[1]),
        "receipts_file_sha256": file_hash(path),
        "scores_file_sha256": file_hash(index_path),
        **({"reused_receipts_file_sha256": replay_digest,
            "reused_scenario_receipts": (len(policies) - len(remaining) + int(BASELINE in replay)) * len(SCENARIOS)}
           if replay_digest else {}),
        "baseline": rows[0],
        "neighbors": summarize([r for r in rows if r["distance_from_p0"] == 1]),
        "configurations_excluding_p0": summarize(rows[1:]),
    }


def compare_windows(output, panel_ids):
    """Compare the same policies across reset panels, excluding P0 and nulls."""
    panels = {p: json.loads((output / f"{p}.scores.json").read_bytes())[1:] for p in panel_ids}
    pairs = []
    for left, right in itertools.combinations(panels, 2):
        paired = list(zip(panels[left], panels[right], strict=True))
        if any(a["policy"] != b["policy"] for a, b in paired):
            raise ValueError("window policies do not match")
        pairs_by_space = {}
        for label, min_distance, max_distance in (("neighbors", 1, 1), ("all_non_baseline", 1, 3)):
            matched = [
                (a["scores"], b["scores"]) for a, b in paired
                if min_distance <= a["distance_from_p0"] <= max_distance
                and a["scores"]["m1"] is not None and b["scores"]["m1"] is not None
            ]
            ranks = pd.DataFrame([
                (a["signed_gain"], b["signed_gain"]) for a, b in matched
            ], columns=["left", "right"]).rank()
            correlation = ranks["left"].corr(ranks["right"]) if (ranks.nunique() > 1).all() else None
            pairs_by_space[label] = {
                "comparable_pairs": len(matched),
                "status_changes": sum(a["status"] != b["status"] for a, b in matched),
                "m1_positive_switches": sum((a["m1"] > 0) != (b["m1"] > 0) for a, b in matched),
                "strict_signed_gain_reversals": sum(a["signed_gain"] * b["signed_gain"] < 0 for a, b in matched),
                "signed_gain_spearman": float(correlation) if correlation is not None else None,
            }
        pairs.append({"panels": [left, right], **pairs_by_space})
    return pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="new directory for outputs")
    kind = parser.add_mutually_exclusive_group(required=True)
    kind.add_argument("--fixture", action="store_true")
    kind.add_argument("--development", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--panel", action="append", choices=PANELS)
    parser.add_argument("--neighbors-only", action="store_true")
    parser.add_argument("--reuse", type=Path, help="reuse already verified receipts from matching panels")
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=1)
    args = parser.parse_args()
    if args.development and not args.manifest_sha256:
        parser.error("--development requires the custodian's --manifest-sha256")
    if args.panel and len(set(args.panel)) != len(args.panel):
        parser.error("panels must be distinct")
    if args.development:
        source = args.development.resolve(strict=True)
        check_prefix(source, args.manifest_sha256)
    output = args.output.resolve()
    if args.development and (output.is_relative_to(source) or source.is_relative_to(output)):
        parser.error("use a new output directory outside the development input")
    output.mkdir(parents=True)
    if args.fixture:
        source = output / "synthetic-source"
        # Reuse the original fixture generator, ending synthetic observations in development.
        with patch.dict(m1_offline_demo.PANEL_RANGES, {"audit": ("2020-01-02", CUTOFF)}):
            m1_offline_demo.write_fixture(source)
    market = load_existing_data(source)
    if market["sessions"][-1] != CUTOFF:
        raise ValueError("last SPY session must be the development cutoff")
    if market["bars"]["date"].max() > CUTOFF:
        raise ValueError("found data after the allowed development cutoff")
    all_policies = [PolicySpec(*values) for values in itertools.product(
        (10, 20, 30, 40, 50, 60), (1.0, 1.25, 1.5, 1.75, 2.0), (5, 10, 20)
    )]
    assert len(all_policies) == 90 and sum(distance(p) == 1 for p in all_policies) == 11
    policies = sorted((p for p in all_policies if 0 < distance(p) <= (1 if args.neighbors_only else 3)), key=distance)
    report = {
        "scope": "synthetic_software_fixture" if args.fixture else "historical_development",
        "runtime": {"python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__,
                    "sqlite": sqlite3.sqlite_version},
        "source_sha256": {
            f: file_hash(ROOT / f) for f in (
                "core/backtest_fills.py", "core/price_volume_research.py", "core/price_volume_agents.py",
                "scripts/m1_offline_demo.py", str(Path(__file__).resolve().relative_to(ROOT)),
            )
        },
        "master_input_sha256": market["input_hashes"],
        "retrospective_universe": retrospective_universe(market),
        "policies_per_panel_including_p0": len(policies) + 1,
        "scenarios_per_policy": len(SCENARIOS),
        "panels": {},
    }
    for panel in args.panel or PANELS:
        end = PANELS[panel][1]
        if end == CUTOFF:
            data = market
        else:
            prefix = output / "prefixes" / panel
            prepare_research_prefix(source, prefix, end=end, retrospective_smoke=retrospective_universe(market))
            data = load_existing_data(prefix)
        report["panels"][panel] = evaluate_panel(panel, data, policies, args.jobs, output, args.reuse)
        report["paired_window_diagnostics"] = compare_windows(output, report["panels"])
        (output / "summary.json").write_bytes(canonical_json_bytes(report))
        print(panel, "finished", flush=True)


if __name__ == "__main__":
    main()
