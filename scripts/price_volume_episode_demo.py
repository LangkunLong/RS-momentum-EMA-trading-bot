"""Reproduce #179's known-answer comparison using the M1 synthetic market fixture."""

from __future__ import annotations

import argparse
from pathlib import Path

from core.price_volume_agents import canonical_json_bytes, file_hash, policy_hash
from core.price_volume_episodes import (
    MAX_SLOTS,
    MODES,
    P0_HASH,
    EpisodeSpec,
    compare_episode_reports,
    run_episode,
    seeded_worker,
    worker_response,
)
from core.price_volume_research import PolicySpec, prepare_research_prefix
from scripts.m1_offline_demo import write_fixture

START, END = "2021-01-04", "2022-12-30"
SEED = 179
TARGET = PolicySpec(volume_multiplier=1.75, exit_sessions=5)


def scripted_worker(agent, request, *, runtime, worker_dir):
    slot, prior = request["proposal_index"], request["sequential_feedback"]
    parent = P0_HASH
    if slot == 1:
        change = {"volume_multiplier": 1.75}
        rationale = "A higher volume requirement may screen out weak breakouts."
    elif slot == 2:
        if prior["candidate_policy_hash"] in request["allowed_parent_policy_hashes"]:
            parent = prior["candidate_policy_hash"]
        change = {"exit_sessions": 5}
        rationale = "Test whether an earlier exit reduces the price deterioration after a breakout."
    else:
        change = {"breakout_sessions": 30}
        rationale = "Test a longer breakout window as an alternative explanation for weak returns."
    return worker_response(request, parent, change, rationale)


def prepare_fixture(output: Path) -> Path:
    output.mkdir(parents=True, exist_ok=True)
    source, prefix = output / "fixture-source", output / "development-prefix"
    if not source.exists():
        write_fixture(source, chained_task=True)
    if not prefix.exists():
        prepare_research_prefix(source, prefix, end=END)
    return prefix


def demonstrate(output: Path) -> dict:
    prefix = prepare_fixture(output)
    arms = {}
    for name, worker in (("scripted", scripted_worker), (f"uniform-{SEED}", seeded_worker(SEED))):
        arms[name] = {
            mode: run_episode(
                output / name / mode, data_root=prefix, spec=EpisodeSpec(START, END, mode),
                worker=worker, researcher_id=name,
            )
            for mode in MODES
        }

    # The assessor checks all one-edit neighbors separately. The three-slot workers receive only their own results.
    neighborhood = run_episode(
        output / "assessor-one-edit-neighborhood", data_root=prefix,
        spec=EpisodeSpec(START, END, "fixed-p0", MAX_SLOTS), worker=seeded_worker(SEED),
        researcher_id=f"uniform-{SEED}",
    )
    fixed, chained = (arms["scripted"][mode] for mode in MODES)
    intermediate, target, _ = chained["experiments"]
    first_score, target_score = intermediate["p0_score"], target["p0_score"]
    one_edit = neighborhood["researcher_evaluation"]
    assert one_edit["distinct_comparable_candidates"] == MAX_SLOTS and one_edit["best_eligible_m1_gain"] == 0
    assert first_score["comparable"] and first_score["signed_worst_cagr_gain"] < 0
    assert target["parent_policy_hash"] == intermediate["candidate_policy_hash"]
    assert target["candidate_policy_hash"] == policy_hash(TARGET) and target_score["measured_gain_pass"]
    assert fixed["researcher_evaluation"]["best_eligible_m1_gain"] == 0

    report = {
        "report_version": "price-volume-episode-demo/v1", "synthetic_only": True, "seed": SEED,
        "one_edit_neighborhood": {"size": MAX_SLOTS, "best_eligible_m1_gain": one_edit["best_eligible_m1_gain"]},
        "target": target["candidate_policy"], "target_parent": intermediate["candidate_policy"],
        "target_intermediate_signed_gain": first_score["signed_worst_cagr_gain"],
        "arms": {},
        "paired_comparisons": {name: compare_episode_reports(*(pair[mode] for mode in MODES)) for name, pair in arms.items()},
    }
    for name, pair in arms.items():
        report["arms"][name] = {}
        for mode, episode in pair.items():
            path = output / name / mode / "report.json"
            report["arms"][name][mode] = {
                "report_sha256": file_hash(path), "researcher_evaluation": episode["researcher_evaluation"],
                "resources": {key: value for key, value in episode["resources"].items() if key != "model"},
                "provider_dispatch_intents": episode["resources"]["model"]["provider_dispatch_intents"],
                "worker_meter": {key: value for key, value in episode["resources"]["model"].items() if key != "calls"},
                "lineage": [
                    {key: row[key] for key in (
                        "experiment_id", "parent_policy_hash", "candidate_policy_hash", "actual_change", "hypothesis_outcome",
                    )}
                    for row in episode["experiments"]
                ],
            }
    (output / "comparison.json").write_bytes(canonical_json_bytes(report))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = demonstrate(args.output.resolve())
    print(canonical_json_bytes(result).decode(), end="")


if __name__ == "__main__":
    main()
