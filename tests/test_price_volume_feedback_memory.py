from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

import core.price_volume_agents as m1
import core.price_volume_feedback as study
from core.price_volume_feedback_memory import (
    build_memory_index, freeze_memory_snapshot, load_memory_snapshot, retrieve_memory,
)
from core.price_volume_feedback_report import feedback_report
from core.price_volume_research import prepare_research_prefix
from tests.test_price_volume_feedback import _worker


@pytest.fixture
def development(synthetic_research_bundle, tmp_path):
    root = tmp_path / "development"
    prepare_research_prefix(synthetic_research_bundle, root, end=study.PANEL[1])
    return root


def _negative_worker(agent, request, *, runtime, worker_dir):
    result = _worker(agent, request, runtime=runtime, worker_dir=worker_dir)
    prediction = result["response"]["prediction"]
    prediction.update(rationale="Donor rationale stays in the original settled response.", minimum_effect=1_000)
    return result


def test_persistent_memory_is_scoped_and_replays_after_source_growth_and_relocation(development, tmp_path):
    donor_arms = []
    for run in ("first", "second"):
        output = tmp_path / run
        study.run_feedback_study(output, data_root=development, pairs=1, worker=_negative_worker)
        donor_arms.append(output / "pair-1" / "enriched")
    snapshot = tmp_path / "snapshot.json"
    manifest = freeze_memory_snapshot(snapshot, donor_arms)
    assert len({item["journal_id"] for item in manifest["sources"]}) == 2

    calls = []

    def worker(agent, request, *, runtime, worker_dir):
        result = _negative_worker(agent, request, runtime=runtime, worker_dir=worker_dir)
        calls.append(request)
        for item in request.get("historical_feedback", {}).get("items", []):
            result["response"]["evidence_ids"].append(item["evidence_id"])
        return result

    output = tmp_path / "comparison"
    settings = dict(data_root=development, pairs=1, comparison="memory", memory_snapshot=snapshot)
    study.run_feedback_study(output, worker=worker, **settings)
    assert len(calls) == 8
    predecessor, historical = calls[:2]
    assert predecessor["diagnostics"] == historical["diagnostics"]
    assert predecessor["allowed_parent_policy_hashes"] == historical["allowed_parent_policy_hashes"]
    assert "historical_feedback" not in predecessor
    assert historical["sequential_feedback"] is None
    assert study._request_size(historical) <= m1.MAX_REQUEST_BYTES
    assert historical["historical_feedback"]["eligible_count"] == 8
    assert historical["evaluation_packet"]["evidence_ids"] == historical["evidence_ids"]
    assert any(item["finding"] == "refuted" for item in historical["historical_feedback"]["items"])
    donor_journals = {
        source["journal_id"]: m1.CampaignJournal(arm) for source, arm in zip(manifest["sources"], donor_arms, strict=True)
    }
    for item in historical["historical_feedback"]["items"]:
        assert item["origin"] == "prior_session"
        assert "rationale" not in item["prediction"]
        journal = donor_journals[item["source"]["journal_id"]]
        [proposal] = journal.find("feedback_proposal", "event_id", item["source"]["event_id"])
        assert proposal["sequence"] == item["source"]["sequence"]
        assert m1.content_hash(proposal["payload"]) == item["source"]["payload_sha256"]
        for receipt in item["receipts"].values():
            [source] = journal.find("policy_evaluated", "event_id", receipt["receipt_id"])
            assert source["sequence"] == receipt["sequence"]
            assert m1.content_hash(source["payload"]["result"]) == receipt["receipt_sha256"]

    saved = feedback_report(output)
    arms = saved[0]["pairs"][0]["arms"]
    usage = arms["deterministic"]["historical_feedback"]
    assert usage["prior_session_shown"] and usage["negative_cited"]
    assert arms["enriched"]["dispatches"] == arms["deterministic"]["dispatches"] == 4
    assert arms["enriched"]["candidate_scenario_evaluations"] == 6
    assert arms["deterministic"]["candidate_scenario_evaluations"] == 0
    assert arms["deterministic"]["receipt_cache_hits"] == 6
    assert arms["deterministic"]["comparable"] == arms["enriched"]["comparable"] == 3
    assert arms["deterministic"]["duplicates"] == arms["enriched"]["duplicates"] == 1
    [first] = [selection for selection in usage["selections"] if selection["event_id"] == "proposal:1"]
    assert first["packed"] == first["shown"] == first["cited"]
    assert len(first["retrieved"]) == 8
    assert first["omitted_by_budget"] > 0
    deterministic = m1.CampaignJournal(output / "pair-1" / "deterministic")
    [reused] = deterministic.find("policy_evaluation_reused", "event_id", "proposal:1:base")
    source = reused["payload"]["source"]
    policy_hash = reused["payload"]["policy_hash"]
    assert all(item["policy_hash"] != policy_hash for item in historical["historical_feedback"]["items"])
    [original] = donor_journals[source["journal_id"]].find("policy_evaluated", "event_id", source["receipt_id"])
    assert source["sequence"] == original["sequence"]
    assert source["receipt_sha256"] == m1.content_hash(original["payload"]["result"])
    assert reused["payload"]["result"] == original["payload"]["result"]

    # A session that reused receipts still supplies finalized evidence and reusable results.
    next_snapshot = tmp_path / "next-snapshot.json"
    freeze_memory_snapshot(next_snapshot, [deterministic.directory])
    identity = deterministic.read("campaign_started")[0]["payload"]["identity"]
    next_index = {}
    load_memory_snapshot(next_snapshot, output=tmp_path / "next", identity=identity, receipt_index=next_index)
    assert next_index[policy_hash].receipts["base"]["receipt_sha256"] == source["receipt_sha256"]

    # A later proposal, as well as unrelated protected data, is outside the
    # pinned prefix. A moved source still resolves to its original identity.
    latest = m1.CampaignJournal(donor_arms[1])
    latest.append("policy_evaluated", {"event_id": "protected-audit-canary"})
    latest.append("feedback_proposal", {"event_id": "future-canary", "slot": 99})
    relocated = donor_arms[1].rename(tmp_path / "relocated-arm")
    manifest["sources"][1]["journal"] = str(relocated / "events.sqlite3")
    snapshot.write_bytes(m1.canonical_json_bytes(manifest))

    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("replay dispatched a settled call")

    study.run_feedback_study(output, worker=unexpected_dispatch, **settings)
    assert feedback_report(output) == saved


def test_snapshot_rejects_search_scope_changes_and_mutation(development, tmp_path):
    donor = tmp_path / "donor"
    study.run_feedback_study(donor, data_root=development, pairs=1, worker=_negative_worker)
    snapshot = tmp_path / "snapshot.json"
    with pytest.raises(m1.CampaignBlocked, match="A0 development feedback model-arm journal"):
        freeze_memory_snapshot(snapshot, [donor / "pair-1" / "search"])

    arm = donor / "pair-1" / "enriched"
    freeze_memory_snapshot(snapshot, [arm])
    data = study.load_existing_data(development)
    scope = study._identity(development, data, 1)
    with pytest.raises(m1.CampaignBlocked, match="does not match.*scope"):
        load_memory_snapshot(snapshot, output=tmp_path / "new", identity={**scope, "retrospective_universe": True})
    with pytest.raises(m1.CampaignBlocked, match="active study arm"):
        load_memory_snapshot(snapshot, output=donor, identity=scope)
    _, records = load_memory_snapshot(snapshot, output=tmp_path / "new", identity=scope)
    [duplicate] = [record for record in records if record["finding"] == "duplicate"]
    assert duplicate["duplicate_of"] == records[0]["evidence_id"]
    assert duplicate["hypothesis_outcome"]["verdict"] == "inconclusive"
    assert duplicate["receipts"] == {}
    old_runtime_index = {}
    _, old_runtime_records = load_memory_snapshot(
        snapshot, output=tmp_path / "new", identity={**scope, "pandas_version": "other"},
        receipt_index=old_runtime_index,
    )
    assert old_runtime_records == records
    assert not old_runtime_index

    # Change a non-projected event inside the manifest's exact frozen prefix.
    # Provenance checking covers it even though it never reaches the model.
    with closing(sqlite3.connect(arm / "events.sqlite3")) as database, database:
        database.execute("DROP TRIGGER events_no_update")
        database.execute("UPDATE events SET payload_json='{}' WHERE event_type='reserved'")
    output = tmp_path / "new"
    with pytest.raises(m1.CampaignBlocked, match="source prefix changed"):
        study.run_feedback_study(output, data_root=development, pairs=1, comparison="memory", memory_snapshot=snapshot)
    assert not output.exists()


def test_relevance_recency_and_opposing_outcomes_at_long_horizon(tmp_path):
    def item(name, *, field="exit_sessions", finding="supported"):
        return {
            "evidence_id": name, "changes": {field: 20}, "policy_hash": name,
            "prediction": {"metric": "closed_trades"}, "finding": finding, "receipts": {"base": {}},
        }

    refuted = item("old-refutation", field="breakout_sessions", finding="refuted")
    supported = item("old-support", field="breakout_sessions")
    records = [refuted, supported, *(item(f"unrelated-{i}") for i in range(10_000))]
    with closing(sqlite3.connect(":memory:")) as index:
        build_memory_index(index, records)
        query = {
            "database": tmp_path / "unread.sqlite3", "slot": 1, "previous": None,
            "previous_change": "breakout_sessions",
        }
        eligible, ranked = retrieve_memory(index, recent=False, **query)
        _, recent = retrieve_memory(index, recent=True, **query)
    assert eligible == 10_002
    assert [row["evidence_id"] for row in ranked[:2]] == ["old-refutation", "old-support"]
    assert all(row["origin"] == "prior_session" for row in ranked)
    assert recent[0]["evidence_id"] == "unrelated-9999"
    assert not {row["evidence_id"] for row in recent} & {"old-refutation", "old-support"}
