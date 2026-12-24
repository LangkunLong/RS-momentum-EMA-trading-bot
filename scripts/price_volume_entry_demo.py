"""Run an offline EMA entry experiment and a receipt-informed follow-up."""

from __future__ import annotations

import argparse
from pathlib import Path

from core.price_volume_agents import CampaignJournal, canonical_json_bytes, content_hash, policy_hash
from core.price_volume_episodes import P0_HASH, EpisodeSpec, run_episode, worker_response
from core.price_volume_research import PolicySpec, prepare_research_prefix
from scripts.m1_offline_demo import write_fixture
from scripts.price_volume_episode_demo import END, START


def scripted_worker(agent, request, *, runtime, worker_dir):
    prior = request["sequential_feedback"]
    parent = P0_HASH
    if prior is None:
        change = {"entry_rule": "ema_cross"}
        rationale = "A close crossing above its EMA may capture recoveries before a recent-high breakout."
    else:
        if prior["candidate_policy_hash"] in request["allowed_parent_policy_hashes"]:
            parent = prior["candidate_policy_hash"]
        if prior["hypothesis_outcome"]["verdict"] == "rejected":
            change = {"volume_multiplier": 1.75}
            rationale = (
                f"{prior['evidence_id']} missed the paired CAGR forecast. "
                "Test whether a stricter volume gate improves returns by excluding weaker signals."
            )
        else:
            change = {"exit_sessions": 5}
            rationale = (
                f"{prior['evidence_id']} did not reject the recovery hypothesis. "
                "Test whether an earlier exit improves returns after those entries."
            )
    return worker_response(request, parent, change, rationale)


def demonstrate(output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    source, prefix, episode = (output / name for name in ("fixture-source", "development-prefix", "episode"))
    if not source.exists():
        write_fixture(source, ema_task=True)
    if not prefix.exists():
        prepare_research_prefix(source, prefix, end=END)
    report = run_episode(
        episode, data_root=prefix, spec=EpisodeSpec(START, END, "multi-step", 2, alternative_entry=True),
        worker=scripted_worker, researcher_id="scripted-entry-182",
    )
    assert report["status"] == "complete"
    first, followup = report["experiments"]
    assert first["status"] == followup["status"] == "valid"
    assert first["actual_change"] == {"field": "entry_rule", "from": "breakout", "to": "ema_cross"}
    assert first["hypothesis_outcome"]["verdict"] == "rejected"
    assert followup["parent_policy_hash"] == first["candidate_policy_hash"]
    assert followup["candidate_policy_hash"] == policy_hash(PolicySpec(entry_rule="ema_cross", volume_multiplier=1.75))
    assert followup["used_evidence_ids"] == [first["experiment_id"]]
    assert followup["prediction"]["prior_verdict"] == first["hypothesis_outcome"]["verdict"]
    assert report["resources"]["model"]["provider_dispatch_intents"] == 0

    journal = CampaignJournal(episode)
    for scenario, link in first["receipt_links"]["candidate"].items():
        raw = journal.find("policy_evaluated", "event_id", link["source_event_id"])[0]["payload"]["result"]
        p0 = journal.find("policy_evaluated", "event_id", f"p0:{scenario}")[0]["payload"]["result"]
        assert content_hash(raw) == link["result_sha256"]
        assert raw["policy"]["entry_rule"] == "ema_cross"
        assert {fill["date"] for fill in p0["fills"] if fill["side"] == "BUY"} < {
            fill["date"] for fill in raw["fills"] if fill["side"] == "BUY"
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = demonstrate(args.output.resolve())
    print(canonical_json_bytes(result).decode(), end="")


if __name__ == "__main__":
    main()
