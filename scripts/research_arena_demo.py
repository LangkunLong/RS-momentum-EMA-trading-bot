"""Run four small synthetic capability checks for the offline research arena."""

from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from core.price_volume_agents import canonical_json_bytes, content_hash
from core.price_volume_research import (
    BASE_COST_SCENARIO,
    STRESS_COST_SCENARIO,
    PolicySpec,
    evaluate_policy,
    load_existing_data,
)
from core.selection.arena import ArenaPlan, Block, run_arena
from scripts.m1_offline_demo import write_fixture

CASES = ("positive", "null", "reversal", "delayed")
POLICIES = ("p0", "ema", "cash")


def synthetic_case(case: str, *, perturb: tuple[int, str, int] | None = None) -> tuple[ArenaPlan, list[dict]]:
    if case not in CASES:
        raise ValueError("unknown synthetic case")
    receipts, blocks = [], []
    for i in range(12):
        gross = {"p0": 110, "ema": -70, "cash": 0}
        if case == "null":
            gross = dict.fromkeys(POLICIES, 0)
        elif case == "reversal" and i >= 6:
            gross["p0"], gross["ema"] = gross["ema"], gross["p0"]
        if perturb is not None and perturb[0] == i:
            gross[perturb[1]] = perturb[2]
        receipt = {
            "block": i,
            "net_bps": {
                scenario: {policy: value - (cost if policy != "cash" else 0) for policy, value in gross.items()}
                for (scenario, cost) in (("base", 10), ("stress", 20))
            },
            "assessor_sha256": content_hash({"fixture": "gross-minus-fixed-cost/v1", "gross_bps": gross}),
        }
        opens = 2 + i * 4
        release = 8 if case == "delayed" and i == 0 else opens + 2
        blocks.append(Block(opens, opens + 1, release, content_hash(receipt)))
        receipts.append(receipt)
    return ArenaPlan(POLICIES, tuple(blocks), lookback=1), receipts


def evaluator_smoke(output: Path) -> dict:
    """Exercise the unchanged price/fill path on synthetic OHLCV only."""
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output, prefix="synthetic-assessor-") as directory:
        fixture = Path(directory) / "fixture"
        write_fixture(fixture, ema_task=True)
        data = load_existing_data(fixture)
    windows = (("2021-01-04", "2021-04-30"), ("2021-05-03", "2021-06-30"))
    all_results, receipts = [], []
    for i, (start, end) in enumerate(windows):
        results = {
            scenario.scenario_id: {
                key: evaluate_policy(data, policy, start=start, end=end, friction_scenario=scenario)
                for key, policy in (("p0", PolicySpec()), ("ema", PolicySpec(entry_rule="ema_cross")))
            }
            for scenario in (BASE_COST_SCENARIO, STRESS_COST_SCENARIO)
        }
        if any(result["status"] != "complete" for by_policy in results.values() for result in by_policy.values()):
            raise ValueError("incomplete synthetic portfolio measurement")
        all_results.append(results)
        receipts.append({
            "block": i, "assessor_sha256": content_hash(results),
            "net_bps": {
                scenario: {
                    "cash": 0, **{key: round(result["metrics"]["total_return"] * 10_000)
                                  for key, result in by_policy.items()},
                }
                for scenario, by_policy in results.items()
            },
        })
    blocks = tuple(Block(2 + i * 4, 3 + i * 4, 4 + i * 4, content_hash(row)) for i, row in enumerate(receipts))
    arena = run_arena(output / "ledger", ArenaPlan(POLICIES, blocks), receipts.__getitem__)
    raw = [result for block in all_results for by_policy in block.values() for result in by_policy.values()]
    return {
        "scope": "synthetic-capability-only", "scenarios": len(raw),
        "scenario_receipts_with_fills": sum(bool(result["fills"]) for result in raw),
        "assessor_sha256": [row["assessor_sha256"] for row in receipts], "arena": arena,
    }


def demonstrate(output: Path) -> dict:
    cases = {}
    for case in CASES:
        plan, receipts = synthetic_case(case)
        report = run_arena(output / case, plan, receipts.__getitem__)
        if case == "reversal":
            choices = report["arms"]["shown"]["choices"]
            report["shown_reversal_delay_blocks"] = next(
                (i for i, choice in enumerate(choices[6:]) if choice == "ema"), None,
            )
        cases[case] = report
    return {
        "scope": "synthetic-capability-only", "provider_calls": 0, "cases": cases,
        "evaluator_smoke": evaluator_smoke(output / "evaluator"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = demonstrate(args.output.resolve())
    print(canonical_json_bytes(report).decode(), end="")


if __name__ == "__main__":
    main()
