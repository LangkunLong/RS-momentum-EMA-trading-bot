"""Provider-free capabilities of the chronological research arena."""

from copy import deepcopy
from dataclasses import replace

import pytest

from core import research_arena
from core.price_volume_agents import CampaignJournal, canonical_json_bytes
from core.selection import arena
from core.selection.arena import run_arena
from scripts.research_arena_demo import demonstrate, evaluator_smoke, synthetic_case


def test_legacy_import_preserves_symbols_and_report(tmp_path):
    for name in ("ARMS", "SCENARIOS", "SCHEMA", "ArenaPlan", "Block", "decision_view", "run_arena"):
        assert getattr(research_arena, name) is getattr(arena, name)

    plan, receipts = synthetic_case("delayed")
    legacy = research_arena.run_arena(tmp_path / "legacy", plan, receipts.__getitem__)
    current = run_arena(tmp_path / "current", plan, receipts.__getitem__)
    assert canonical_json_bytes(legacy) == canonical_json_bytes(current)


def test_known_edge_reversal_and_null_controls(tmp_path):
    report = demonstrate(tmp_path / "arena")
    assert report["scope"] == "synthetic-capability-only"
    assert report["provider_calls"] == 0
    cases = report["cases"]
    assert cases["positive"]["arms"]["shown"]["sum_net_stress_bps"] > 0
    assert cases["positive"]["arms"]["shown"]["choices"][:2] == ["cash", "p0"]
    assert cases["reversal"]["arms"]["shown"]["choices"][6:8] == ["p0", "ema"]
    assert cases["reversal"]["shown_reversal_delay_blocks"] == 1
    assert cases["null"]["arms"]["shown"]["choices"] == ["cash"] * 12
    assert cases["null"]["arms"]["shown"]["switches"] == 0
    assert cases["null"]["arms"]["fixed"]["sum_net_stress_bps"] < 0
    assert cases["delayed"]["arms"]["shown"]["choices"][:3] == ["cash", "cash", "p0"]
    for case in cases.values():
        assert case["arms"]["masked"]["choices"] == ["cash"] * 12
        assert set(case["arms"]) == {"shown", "masked", "fixed", "seeded", "cash"}


def test_future_changes_affect_only_later_shown_inputs(tmp_path):
    plan, receipts = synthetic_case("positive")
    altered, altered_receipts = synthetic_case("positive", perturb=(2, "p0", -500))
    before = run_arena(tmp_path / "original", plan, receipts.__getitem__)
    after = run_arena(tmp_path / "altered", altered, altered_receipts.__getitem__)
    assert before["decisions"][:3] == after["decisions"][:3]
    assert before["decisions"][3]["arms"]["shown"] != after["decisions"][3]["arms"]["shown"]
    for a, b in zip(before["decisions"], after["decisions"], strict=True):
        for arm in ("masked", "seeded", "fixed", "cash"):
            assert a["arms"][arm] == b["arms"][arm]
    assert before["decisions"][0]["arms"]["shown"] == before["decisions"][0]["arms"]["masked"]


def test_delayed_feedback_enters_only_after_cutoff(tmp_path):
    plan, receipts = synthetic_case("delayed")
    plan = replace(plan, lookback=2)
    report = run_arena(tmp_path / "run", plan, receipts.__getitem__)
    assert report["decisions"][1]["arms"]["shown"]["evidence_blocks"] == []
    assert report["decisions"][2]["arms"]["shown"]["evidence_blocks"] == [0, 1]
    # A release at the cutoff is not yet available to the chooser.
    blocks = list(plan.blocks)
    blocks[0] = replace(blocks[0], release_tick=5)
    tied = run_arena(tmp_path / "tie", replace(plan, blocks=tuple(blocks)), receipts.__getitem__)
    assert tied["decisions"][1]["arms"]["shown"]["evidence_blocks"] == []


@pytest.mark.parametrize("problem", ["missing", "incomplete", "wrong block", "wrong value", "bool"])
def test_nonmatching_or_missing_receipt_stops_before_settlement(tmp_path, problem):
    plan, receipts = synthetic_case("positive")
    wrong = deepcopy(receipts[0])
    if problem == "missing":
        wrong = None
    elif problem == "incomplete":
        del wrong["net_bps"]["base"]["ema"]
    elif problem == "wrong block":
        wrong["block"] = 1
    elif problem == "wrong value":
        wrong["net_bps"]["base"]["p0"] += 1
    else:
        wrong["net_bps"]["stress"]["cash"] = False
    path = tmp_path / "run"
    with pytest.raises(ValueError, match="receipt"):
        run_arena(path, plan, lambda _: wrong)
    journal = CampaignJournal(path)
    assert len(journal.read("arena_commit")) == 1
    assert not journal.read("arena_settle")
    recovered = run_arena(path, plan, receipts.__getitem__)
    assert len(recovered["decisions"]) == len(plan.blocks)
    assert len(journal.read("arena_commit")) == len(journal.read("arena_settle")) == len(plan.blocks)


def test_replay_is_idempotent_and_rejects_conflicts(tmp_path):
    plan, receipts = synthetic_case("positive")
    path = tmp_path / "run"
    before = run_arena(path, plan, receipts.__getitem__)

    def no_reread(_):
        pytest.fail("a settled receipt must not be read again")

    assert run_arena(path, plan, no_reread) == before
    with pytest.raises(ValueError, match="identity"):
        run_arena(path, replace(plan, seed=plan.seed + 1), no_reread)
    journal = CampaignJournal(path)
    journal.append("arena_commit", before["decisions"][0])
    with pytest.raises(ValueError, match="unexpected"):
        run_arena(path, plan, no_reread)


def test_conflicting_journal_prefix_cannot_continue(tmp_path):
    plan, _ = synthetic_case("positive")
    path = tmp_path / "run"
    with pytest.raises(ValueError, match="receipt"):
        run_arena(path, plan, lambda _: None)
    CampaignJournal(path).append("arena_commit", {"block": 1})
    with pytest.raises(ValueError, match="event order"):
        run_arena(path, plan, lambda _: pytest.fail("unexpected receipt read"))


def test_overlapping_windows_and_premature_release_are_invalid():
    plan, _ = synthetic_case("positive")
    blocks = list(plan.blocks)
    blocks[1] = replace(blocks[1], open_tick=blocks[0].close_tick)
    with pytest.raises(ValueError, match="overlap"):
        replace(plan, blocks=tuple(blocks))
    with pytest.raises(ValueError, match="release"):
        replace(blocks[0], release_tick=blocks[0].close_tick - 1)


def test_two_synthetic_panels_use_existing_fill_evaluator(tmp_path):
    output = tmp_path / "evaluator"
    evidence = evaluator_smoke(output)
    assert evidence["scope"] == "synthetic-capability-only"
    assert evidence["scenarios"] == 8
    assert evidence["scenario_receipts_with_fills"] > 0
    report = evidence["arena"]
    assert report["decisions"][0]["arms"]["shown"]["evidence_blocks"] == []
    assert report["decisions"][1]["arms"]["shown"]["evidence_blocks"] == [0]
    assert report["decisions"][1]["arms"]["masked"]["evidence_blocks"] == []
    assert evidence == evaluator_smoke(output)
