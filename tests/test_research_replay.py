"""Focused acceptance tests for the detached, synthetic-only research snapshot."""
from collections import Counter
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from core.price_volume_agents import canonical_json_bytes, content_hash
from scripts.research_replay.generate import generate
from scripts.research_replay.project import KEYS, SOURCE_REVISION, SOURCE_TREE, snapshot

@pytest.fixture(scope="module")
def database(tmp_path_factory):
    return generate(tmp_path_factory.mktemp("synthetic-replay") / "journal")


def rows(database):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as con:
        return con.execute(
            "SELECT sequence, event_type, payload_json FROM events ORDER BY sequence"
        ).fetchall()


def separate_fixture(database, target, transform):
    # Create delayed/invalid variants in fresh databases; never edit the positive fixture.
    assert not target.exists() and target != database
    mutated = transform(rows(database))
    with closing(sqlite3.connect(target)) as con, con:
        con.execute("CREATE TABLE events (sequence INTEGER PRIMARY KEY, event_type TEXT NOT NULL, payload_json TEXT NOT NULL)")
        con.executemany("INSERT INTO events VALUES (?, ?, ?)", mutated)
    return target


def cents(value):
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def cli(database, output, *, check=True):
    return subprocess.run(
        [sys.executable, "-m", "scripts.research_replay.render", str(database), str(output)],
        capture_output=True, text=True, check=check,
    )


class Markup(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags = []
        self.ids = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        assert not any(name.startswith("on") or name in {"src", "href", "srcdoc", "action"} for name, _ in attrs)
        self.ids.extend(value for name, value in attrs if name == "id")


def test_renderer_is_deterministic_immutable_and_standalone(database, tmp_path):
    raw_before = database.read_bytes()
    before = rows(database)
    assert Counter(row[1] for row in before) == {
        "campaign_started": 1, "shadow_observation": 20, "policy_evaluated": 6, "shadow_feedback": 1,
    }
    left = tmp_path / "left"
    right = tmp_path / "right"
    assert cli(database, left).stdout.strip() == cli(database, right).stdout.strip() == "settled"
    for filename in ("rsi-bot-replay.html", "view.json"):
        assert (left / filename).read_bytes() == (right / filename).read_bytes()
    html = (left / "rsi-bot-replay.html").read_text("utf-8")
    json_bytes = (left / "view.json").read_bytes()
    assert json_bytes == canonical_json_bytes(json.loads(json_bytes)) + b"\n"
    assert cli(database, left, check=False).returncode != 0  # Refuses output reuse.
    assert raw_before == database.read_bytes() and before == rows(database)
    assert not any(Path(str(database) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))
    markup = Markup(html)
    assert not set(markup.tags) & {"script", "iframe", "object", "embed", "form", "link"}
    assert len(markup.ids) == len(set(markup.ids))


def test_one_reconciled_account_six_separate_receipts_and_grounded_explanation(database, tmp_path):
    target = tmp_path / "display"
    cli(database, target)
    view = json.loads((target / "view.json").read_bytes())
    html = (target / "rsi-bot-replay.html").read_text("utf-8")
    assert view["source"] == "fixture" and view["source_revision"] == SOURCE_REVISION
    assert view["source_tree"] == SOURCE_TREE and view["database_sha256"] == sha256(database.read_bytes()).hexdigest()
    assert view["search_seed"] == 174
    assert view["coverage"] == {
        "captured": 20, "expected": 20, "gap_reports": 0, "last_recorded_at": "2020-11-10T23:00:00+00:00",
        "latest_close": "2020-11-10T21:00:00+00:00", "latest_date": "2020-11-10", "unresolved": [],
        "valuation_date": "2020-11-10", "window": ["2020-10-14", "2020-11-10"],
    }
    assert view["snapshot_clock"] == "2020-11-10T23:30:00+00:00"
    journal_receipts = {
        p["event_id"]: p for _, kind, raw in rows(database) if kind == "policy_evaluated" for p in [json.loads(raw)]
    }
    assert [r["receipt_id"] for r in view["comparison"]] == KEYS
    assert len({r["receipt_sha256"] for r in view["comparison"]}) == 6
    for r in view["comparison"]:
        event = journal_receipts[r["receipt_id"]]
        assert r["receipt_sha256"] == event["result_sha256"] == content_hash(event["result"])
        assert r["policy_sha256"] == event["policy_hash"]
        assert r["total_return"] == event["result"]["metrics"]["total_return"]
        assert r["receipt_sha256"] in html and r["policy_sha256"] in html
    account = view["account"]
    assert account["receipt_id"] == "incumbent:base"
    assert account["receipt_sha256"] == journal_receipts["incumbent:base"]["result_sha256"]
    assert account["last_valuation"] == journal_receipts["incumbent:base"]["result"]["last_valuation"]
    assert cents(account["last_valuation"]["equity"]) == Decimal("99960.04")
    assert cents(account["last_valuation"]["cash"]) == Decimal("99960.04")
    assert cents(account["invested_value"]) == cents(account["unrealized_pnl"]) == Decimal("0.00")
    assert cents(account["realized_pnl"]) == Decimal("-39.96")
    assert cents(account["initial_equity"] + sum(f["cash_delta"] for f in account["fills"])) == Decimal("99960.04")
    ids = [fill["fill_id"] for fill in account["fills"]]
    assert len(set(ids)) == len(ids) == 2
    assert all(fill_id.startswith(account["receipt_sha256"] + ":") for fill_id in ids)
    buy, sell = account["fills"]
    assert buy["side"] == "BUY" and buy["exit_reason"] is None
    assert sell["side"] == "SELL" and sell["exit_reason"] == "prior_low_break"
    assert "prior low break" in html
    assert set(buy) == set(sell)
    assert not ({"reason", "entry_reason", "explanation", "rationale", "why"} & set(buy))
    reason = view["feedback"]["prediction"]["rationale"]
    assert reason in html and view["feedback"]["hypothesis_outcome"]["verdict"] == "rejected"
    baseline = journal_receipts["incumbent:base"]["result"]["policy"]
    assert baseline["volume_multiplier"] == 1.5 and baseline["breakout_sessions"] == 20
    for arm, key, value, unit in (("candidate", "volume_multiplier", 2.0, "×"),
                                   ("search", "breakout_sessions", 10, " sessions")):
        persisted = journal_receipts[f"{arm}:base"]["result"]["policy"]
        assert persisted[key] == value
        assert f'<td class="">{baseline[key]}{unit}</td><td class="">{persisted[key]}{unit}</td>' in html
    assert all(token in html for token in (
        "Offline synthetic replay", "not live market data", "not an Alpaca balance", "No follow-up ran",
        "Market session close", "Recorded intake", "Fixed display clock", "20 of 20 sessions captured",
        "P0 incumbent", "Candidate", "Seeded control", "no broker connection",
        "Recorded policy changes", "not reasons for individual fills",
        "does not record an entry rationale for individual fills",
    ))
    assert html.count("P0/base replay ledger") == 1


@pytest.mark.parametrize(("case", "expected"), (
    ("incomplete", "incomplete"),
    ("gapped", "gapped"),
    ("waiting", "awaiting settlement"),
    ("sequence-gap", "mismatch"),
    ("missing-receipt", "mismatch"),
    ("duplicate-receipt", "mismatch"),
    ("stress-digest", "mismatch"),
    ("capture-time", "mismatch"),
))
def test_unverified_journals_cannot_surface_account_or_settlement(case, expected, database, tmp_path):
    def mutate(original):
        if case == "incomplete":
            return original[:8]
        if case == "gapped":
            seq, _, raw = original[8]
            p = json.loads(raw)
            p.pop("bars")
            p["missing_symbols"] = ["AAA"]
            return original[:8] + [(seq, "shadow_gap", json.dumps(p))]
        if case == "waiting":
            return original[:21]
        if case == "sequence-gap":
            return original[:8] + original[9:]
        if case == "missing-receipt":
            return [(i, kind, raw) for i, (_, kind, raw) in enumerate(original[:24] + original[25:], 1)]
        if case == "duplicate-receipt":
            dup = original[:24] + [original[23]] + original[25:]
            return [(i, kind, raw) for i, (_, kind, raw) in enumerate(dup, 1)]
        if case in {"stress-digest", "capture-time"}:
            idx = 24 if case == "stress-digest" else 8
            seq, kind, raw = original[idx]
            payload = json.loads(raw)
            if case == "stress-digest":
                assert payload["event_id"] == "candidate:stress"  # P0/base is unchanged.
                payload["result"]["metrics"]["final_equity"] += 1000.0
                payload["result_sha256"] = content_hash(payload["result"])
            else:
                payload["recorded_at"] = "2020-10-23T01:00:00+00:00"  # Before actual market close.
            return original[:idx] + [(seq, kind, json.dumps(payload))] + original[idx+1:]
        pytest.fail("missing test mutation")

    source = separate_fixture(database, tmp_path / "variant.sqlite3", mutate)
    target = tmp_path / "rendered"
    crc = sha256(source.read_bytes()).hexdigest()
    assert cli(source, target).stdout.strip() == expected
    assert sha256(source.read_bytes()).hexdigest() == crc
    view = json.loads((target / "view.json").read_bytes())
    html = (target / "rsi-bot-replay.html").read_text("utf-8")
    assert view["status"] == expected and view["account"] is None and view["comparison"] == []
    assert view["feedback"] is None
    assert "Outcome unavailable" in html
    assert all(label not in html for label in (
        "Closing equity", "Available cash", "Simulated fills", "All six verified evaluator receipts",
        "Verdict:", "$99,960.04", "Recorded policy changes",
    ))


@pytest.mark.parametrize("field", ("result_sha256", "policy_hash", "scope_sha256", "evaluation_key"))
def test_stress_receipt_envelope_mismatch_withholds_all_results(field, database, tmp_path):
    def mutate(original):
        changed = []
        for index, (seq, kind, raw) in enumerate(original):
            if kind == "policy_evaluated" and (event := json.loads(raw))["event_id"] == "candidate:stress":
                assert field in event
                event[field] = "0" * 64
                changed.append(index)
                yield seq, kind, json.dumps(event)
            else:
                yield seq, kind, raw
        assert len(changed) == 1  # Only this envelope; P0, the stress result body and feedback are untouched.

    original = rows(database)
    original_digest = sha256(database.read_bytes()).hexdigest()
    target = separate_fixture(database, tmp_path / "bad-envelope.sqlite3", mutate)
    modified = rows(target)
    differing = [(before, after) for before, after in zip(original, modified, strict=True) if before != after]
    ((_, _, before), (_, _, after)), = differing
    before, after = json.loads(before), json.loads(after)
    assert before["event_id"] == after["event_id"] == "candidate:stress"
    assert before.pop(field) != after.pop(field) and before == after

    out = tmp_path / "rendered"
    before_bytes = target.read_bytes()
    assert cli(target, out).stdout.strip() == "mismatch"
    assert target.read_bytes() == before_bytes
    assert sha256(database.read_bytes()).hexdigest() == original_digest
    view = json.loads((out / "view.json").read_bytes())
    assert view["status"] == "mismatch"
    assert view["reason"] == f"Saved receipt envelope mismatch for candidate:stress: {field}."
    assert view["account"] is None and view["comparison"] == [] and view["feedback"] is None
    html = (out / "rsi-bot-replay.html").read_text("utf-8")
    assert "Outcome unavailable" in html
    assert all(label not in html for label in (
        "Closing equity", "Simulated fills", "All six verified evaluator receipts",
        "Verdict:", "$99,960.04", "Recorded policy changes",
    ))


def test_open_position_reconciles_without_defaults(tmp_path):
    database = generate(tmp_path / "open-control", open_lot=True)
    view = snapshot(database)
    assert view["status"] == "settled", view
    account = view["account"]
    mark, = account["last_valuation"]["positions"]
    assert mark["ticker"] == "AAA" and mark["quantity"] > 0
    cash = cents(account["last_valuation"]["cash"])
    value = cents(mark["market_value"])
    assert value > 0 and value == cents(account["invested_value"])
    assert value == cents(Decimal(str(mark["quantity"])) * Decimal(str(mark["last_mark"])))
    equity = cents(account["last_valuation"]["equity"])
    assert cash + value == equity
    assert cents(account["initial_equity"]) + cents(account["realized_pnl"]) + cents(account["unrealized_pnl"]) == equity
    assert cents(account["unrealized_pnl"]) == cents(mark["unrealized_pnl"])


@pytest.mark.parametrize("field", ("hypothesis_outcome", "scores", "comparison", "market_context"))
def test_rehashed_forged_feedback_is_rejected(field, database, tmp_path):
    def mutate(original):
        sequence, kind, raw = original[-1]
        payload = json.loads(raw)
        feedback = payload["feedback"]
        original_digests = feedback["receipts"].copy()
        if field == "hypothesis_outcome":
            feedback[field] = {"verdict": "supported", "signed_effects": {"base": 0.5, "stress": 0.5}}
        elif field == "scores":
            feedback[field]["candidate"]["utility"] = 5.0
        elif field == "comparison":
            feedback[field]["candidate"]["base"] = {}
        else:
            feedback[field]["spy_return_forward_window"] = 8.0
        feedback.pop("evidence_id")
        feedback["evidence_id"] = f"shadow:{content_hash(feedback)}"
        assert feedback["receipts"] == original_digests
        return original[:-1] + [(sequence, kind, json.dumps(payload))]

    candidate = separate_fixture(database, tmp_path / "bad-feedback.sqlite3", mutate)
    assert rows(candidate)[:-1] == rows(database)[:-1]  # All six receipt rows remain unchanged.
    assert snapshot(database)["feedback"]["hypothesis_outcome"]["verdict"] == "rejected"
    view = snapshot(candidate)
    assert view["status"] == "mismatch"
    assert view["reason"] == f"Saved feedback does not match verified evidence: {field}."
    assert view["feedback"] is None and view["account"] is None and view["comparison"] == []


def test_optimized_python_still_generates_settled_fixture(tmp_path):
    output = tmp_path / "optimized-replay"
    result = subprocess.run([sys.executable, "-O", "-m", "scripts.research_replay.generate", str(output)],
                            capture_output=True, text=True, check=True)
    assert Path(result.stdout.strip()) == output / "events.sqlite3"
    assert snapshot(output / "events.sqlite3")["status"] == "settled"


def test_receipt_before_final_capture_is_rejected(database, tmp_path):
    def mutate(original):
        reordered = original[:20] + [original[21], original[20]] + original[22:]
        return [(i, kind, raw) for i, (_, kind, raw) in enumerate(reordered, 1)]

    candidate = separate_fixture(database, tmp_path / "early-receipt.sqlite3", mutate)
    assert snapshot(database)["status"] == "settled"
    view = snapshot(candidate)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == "Capture and settlement event phases are out of order."


def test_valid_other_hypothesis_cannot_be_mislabeled(database, tmp_path, monkeypatch):
    from scripts.research_replay import generate as generator

    original = generator._inputs

    def inputs(*args):
        warmup, plan = original(*args)
        plan["prediction"].update(metric="closed_trades", direction="increase", minimum_effect=1)
        return warmup, plan

    monkeypatch.setattr(generator, "_inputs", inputs)
    alternate = generate(tmp_path / "other-hypothesis")
    assert rows(alternate)[-1][1] == "shadow_feedback"  # A valid settled journal, outside this display's scope.
    assert snapshot(database)["status"] == "settled"
    view = snapshot(alternate)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == "This replay only shows a preregistered maximum-drawdown decrease hypothesis."


def test_gap_must_precede_its_own_capture(database, tmp_path):
    retried = generate(tmp_path / "genuine-gap-retry", retry_gap=True)
    valid = snapshot(retried)
    assert valid["status"] == "settled"
    assert valid["coverage"]["gap_reports"] == 1 and not valid["coverage"]["unresolved"]
    assert valid["comparison"] == snapshot(database)["comparison"]

    def mutate(original):
        gap_index = next(i for i, (_, kind, _) in enumerate(original) if kind == "shadow_gap")
        assert original[gap_index + 1][1] == "shadow_observation"
        assert json.loads(original[gap_index][2])["date"] == json.loads(original[gap_index + 1][2])["date"]
        reordered = (original[:gap_index] + [original[gap_index + 1], original[gap_index]]
                     + original[gap_index + 2:])
        return [(i, kind, raw) for i, (_, kind, raw) in enumerate(reordered, 1)]

    late = separate_fixture(retried, tmp_path / "gap-after-capture.sqlite3", mutate)
    assert rows(late)[-7:] == rows(retried)[-7:]  # Six receipts and settled feedback are unchanged.
    view = snapshot(late)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == "Capture or gap is not for the earliest missing session."


@pytest.mark.parametrize(("field", "value"), (
    ("total_return", 1.0), ("cagr", 1.0), ("max_drawdown", 0.5), ("closed_trade_count", 9),
    ("initial_equity", 120000.0), ("final_equity", 200000.0),
))
def test_rehashed_summary_must_match_equity_and_trades(field, value, database, tmp_path):
    def mutate(original):
        altered = list(original)
        for index, (sequence, kind, raw) in enumerate(original):
            if kind != "policy_evaluated":
                continue
            payload = json.loads(raw)
            if payload["event_id"] != "candidate:stress":
                continue
            payload["result"]["metrics"][field] = value
            digest = content_hash(payload["result"])
            payload["result_sha256"] = digest
            altered[index] = sequence, kind, json.dumps(payload)
            break
        else:
            pytest.fail("fixture did not contain candidate:stress")
        sequence, kind, raw = original[-1]
        payload = json.loads(raw)
        payload["diagnostics"]["candidate"]["stress"]["receipt_sha256"] = digest
        payload["feedback"]["receipts"]["candidate"]["stress"] = digest
        if field in {"cagr", "max_drawdown", "closed_trade_count"}:
            score = payload["feedback"]["scores"]["candidate"]["scenarios"]["stress"]
            key = "closed_trade_count" if field == "closed_trade_count" else field
            score[f"candidate_{key}"] = value
        payload["feedback"].pop("evidence_id")
        payload["feedback"]["evidence_id"] = f'shadow:{content_hash(payload["feedback"])}'
        altered[-1] = sequence, kind, json.dumps(payload)
        return altered

    candidate = separate_fixture(database, tmp_path / "bad-accounting.sqlite3", mutate)
    assert snapshot(database)["status"] == "settled"
    view = snapshot(candidate)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == "Saved evaluator result does not reproduce for candidate:stress."


def rebind_result(original, event_id, replacement):
    """Rebuild ordinary receipt/diagnostic/utility hashes after changing one result."""
    from core import price_volume_agents as m1
    from core import price_volume_shadow as shadow
    from core.price_volume_diagnostics import diagnostic_delta, project_receipt
    from core.price_volume_research import research_utility

    trial = json.loads(original[0][2])["identity"]
    forward = [json.loads(raw) for _, kind, raw in original if kind == "shadow_observation"]
    data = shadow._evaluation_data(trial, forward)
    results = {arm: {} for arm in ("incumbent", "candidate", "search")}
    altered = list(original)
    for i, (seq, kind, raw) in enumerate(original):
        if kind != "policy_evaluated":
            continue
        payload = json.loads(raw)
        arm, scenario = payload["event_id"].split(":")
        if payload["event_id"] == event_id:
            payload["result"] = replacement(payload["result"], data, trial)
            payload["result_sha256"] = content_hash(payload["result"])
            altered[i] = (seq, kind, json.dumps(payload))
        results[arm][scenario] = payload["result"]
    seq, kind, raw = original[-1]
    payload = json.loads(raw)
    diagnostics = {arm: {scenario: project_receipt(result, receipt_id=f"{arm}:{scenario}", data=data)
                         for scenario, result in pair.items()} for arm, pair in results.items()}
    feedback = payload["feedback"]
    feedback["receipts"] = {arm: {scenario: packet["receipt_sha256"] for scenario, packet in pair.items()}
                            for arm, pair in diagnostics.items()}
    comps = ("candidate", "search")
    feedback["scores"] = {arm: research_utility(results["incumbent"], results[arm]) for arm in comps}
    feedback["comparison"] = {arm: {scenario: diagnostic_delta(packet, diagnostics["incumbent"][scenario])
                                    for scenario, packet in diagnostics[arm].items()} for arm in comps}
    feedback["hypothesis_outcome"] = m1._hypothesis_outcome(
        {"response": trial["proposal"]}, feedback["scores"]["candidate"],
    )
    feedback.pop("evidence_id")
    feedback["evidence_id"] = f"shadow:{content_hash(feedback)}"
    altered[-1] = (seq, kind, json.dumps({"feedback": feedback, "diagnostics": diagnostics}))
    return altered


@pytest.mark.parametrize("event_id", KEYS)
def test_rehashed_impossible_execution_price_in_any_arm_is_withheld(event_id, database, tmp_path):
    def impossible(result, data, trial):
        buy = next(fill for fill in result["fills"] if fill["side"] == "BUY")
        assert buy["quantity"] > 0 and buy["gross_value"] > 0
        buy["execution_price"] = 0.0
        return result

    target = separate_fixture(database, tmp_path / "impossible-fill.sqlite3",
                              lambda original: rebind_result(original, event_id, impossible))
    valid = snapshot(database)
    assert valid["status"] == "settled"
    before = target.read_bytes()
    view = snapshot(target)
    assert target.read_bytes() == before
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == f"Saved evaluator result does not reproduce for {event_id}."


def test_coherent_receipt_with_wrong_cost_is_withheld(database, tmp_path):
    from core.backtest_fills import FrictionScenario
    from core.price_volume_research import PolicySpec, evaluate_policy

    event_id = "candidate:stress"

    def wrong_cost(original, data, trial):
        actual = evaluate_policy(data, PolicySpec(**trial["candidate"]), start=original["start"], end=original["end"],
                                 friction_scenario=FrictionScenario("stress", 5, 5, 0))
        assert actual["scenario"]["scenario_id"] == original["scenario"]["scenario_id"]
        assert actual["fills"] != original["fills"]
        return actual

    target = separate_fixture(database, tmp_path / "wrong-cost.sqlite3",
                              lambda original: rebind_result(original, event_id, wrong_cost))
    assert snapshot(database)["status"] == "settled"
    view = snapshot(target)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == f"Saved evaluator result does not reproduce for {event_id}."


def test_gap_intake_cannot_be_later_than_matching_capture(tmp_path):
    from datetime import datetime, timedelta

    retried = generate(tmp_path / "same-time-retry", retry_gap=True)
    assert snapshot(retried)["status"] == "settled"
    def mutate(original):
        altered = list(original)
        index = next(i for i, (_, kind, _) in enumerate(original) if kind == "shadow_gap")
        seq, kind, raw = original[index]
        gap = json.loads(raw)
        capture = json.loads(original[index + 1][2])
        assert capture["date"] == gap["date"] and capture["recorded_at"] == gap["recorded_at"]
        gap["recorded_at"] = (datetime.fromisoformat(gap["recorded_at"]) + timedelta(hours=1)).isoformat()
        gap["seconds_after_close"] += 3600.0
        altered[index] = (seq, kind, json.dumps(gap))
        return altered

    target = separate_fixture(retried, tmp_path / "late-intake.sqlite3", mutate)
    assert rows(target)[-7:] == rows(retried)[-7:]
    view = snapshot(target)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == "Capture and gap intake timestamps must be nondecreasing."


def test_self_hashed_extra_feedback_fields_are_not_exported(database, tmp_path):
    def mutate(original):
        seq, kind, raw = original[-1]
        payload = json.loads(raw)
        feedback = payload["feedback"]
        feedback["unknown"] = "not part of trusted feedback"
        feedback.pop("evidence_id")
        feedback["evidence_id"] = f"shadow:{content_hash(feedback)}"
        return original[:-1] + [(seq, kind, json.dumps(payload))]

    target = separate_fixture(database, tmp_path / "extra-feedback.sqlite3", mutate)
    assert snapshot(database)["status"] == "settled"
    view = snapshot(target)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == "Unexpected settled feedback fields."


def test_input_identity_requires_canonical_preparation(database, tmp_path):
    def mutate(original):
        seq, kind, raw = original[0]
        payload = json.loads(raw)
        payload["identity"]["minimum_closed_trades"] += 1
        return [(seq, kind, json.dumps(payload))] + original[1:21]

    target = separate_fixture(database, tmp_path / "changed-preregistered-constraint.sqlite3", mutate)
    assert snapshot(database)["status"] == "settled"
    view = snapshot(target)
    assert view["status"] == "mismatch" and view["account"] is None
    assert view["reason"] == "Trial identity does not match canonical manual preparation and registration."


@pytest.mark.parametrize(("index", "field"), ((0, "schema_version"), (0, "source"), (-1, "verdict")))
def test_duplicate_json_keys_are_rejected_even_if_values_identical(index, field, database, tmp_path):
    import re

    def mutate(original):
        altered = list(original)
        seq, kind, raw = original[index]
        pattern = r'("' + field + r'"\s*:\s*(?:[0-9]+|"[^"]+"))'
        changed, count = re.subn(pattern, r"\1,\1", raw, count=1)
        assert count == 1 and changed != raw and json.loads(changed) == json.loads(raw)
        altered[index] = (seq, kind, changed)
        return altered

    target = separate_fixture(database, tmp_path / "duplicate-json-key.sqlite3", mutate)
    assert snapshot(database)["status"] == "settled"
    view = snapshot(target)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == "Duplicate JSON field in frozen event."


@pytest.mark.parametrize(("payload", "reason"), (
    (b"{}", "Frozen event rows must contain integer sequence and text fields."),
    ("[]", "Frozen event payload must be a JSON object."),
    ('{"extra":NaN}', "Nonfinite JSON value in frozen event."),
    ("[" * 1500 + "0" + "]" * 1500, ("Frozen source or receipt verification failed (RecursionError).",
                                          "Frozen event payload must be a JSON object.")),
))
def test_malformed_event_payload_fails_closed(payload, reason, database, tmp_path):
    def mutate(original):
        seq, kind, _ = original[0]
        return [(seq, kind, payload)] + original[1:]

    target = separate_fixture(database, tmp_path / "malformed-event.sqlite3", mutate)
    view = snapshot(target)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    # Deep array input can hit the runtime's recursion cap or be rejected as
    # a non-object after successful parsing; neither may expose any evidence.
    assert view["reason"] in (reason if isinstance(reason, tuple) else (reason,))


def test_event_count_is_bounded(database, tmp_path):
    from scripts.research_replay.project import MAX_EVENT_ROWS

    target = separate_fixture(database, tmp_path / "oversized-row-count.sqlite3",
                              lambda _: [(i, "shadow_gap", "{}") for i in range(1, MAX_EVENT_ROWS + 2)])
    view = snapshot(target)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == "Source exceeds the prototype event limit."


@pytest.mark.parametrize("adjacent", range(len(KEYS) - 1))
def test_adjacent_receipt_swap_rejected_despite_unchanged_payloads(adjacent, database, tmp_path):
    def mutate(original):
        altered = list(original)
        indices = [i for i, (_, kind, _) in enumerate(original) if kind == "policy_evaluated"]
        a, b = indices[adjacent:adjacent + 2]
        seq_a, kind_a, raw_a = altered[a]
        seq_b, kind_b, raw_b = altered[b]
        altered[a] = (seq_a, kind_a, raw_b)
        altered[b] = (seq_b, kind_b, raw_a)
        return altered

    target = separate_fixture(database, tmp_path / "swapped-receipts.sqlite3", mutate)
    assert rows(target)[-1] == rows(database)[-1]
    view = snapshot(target)
    assert view["status"] == "mismatch" and view["feedback"] is None and view["account"] is None
    assert view["reason"] == "Expected the six receipts in pinned arm/scenario evaluation order."


@pytest.fixture(scope="module")
def retried_database(tmp_path_factory):
    return generate(tmp_path_factory.mktemp("typed-gap-retry") / "journal", retry_gap=True)


@pytest.mark.parametrize(("event", "path", "replacement"), (
    ("campaign_started", ("identity",), []),
    ("campaign_started", ("identity", "context"), []),
    ("campaign_started", ("identity", "context", "evaluation_packet"), None),
    ("campaign_started", ("identity", "proposal"), 1),
    ("campaign_started", ("identity", "proposal", "changes"), []),
    ("campaign_started", ("identity", "proposal", "prediction"), None),
    ("campaign_started", ("identity", "proposal", "evidence_ids"), "warmup"),
    ("campaign_started", ("identity", "sessions"), None),
    ("campaign_started", ("identity", "sessions", 0), []),
    ("campaign_started", ("identity", "warmup"), {}),
    ("campaign_started", ("identity", "warmup", 0), 4),
    ("campaign_started", ("identity", "warmup", 0, "bars"), None),
    ("campaign_started", ("identity", "warmup", 0, "bars", 0), []),
    ("campaign_started", ("identity", "source_hashes"), None),
    ("campaign_started", ("identity", "incumbent"), []),
    ("shadow_observation", ("bars",), None),
    ("shadow_observation", ("bars", 0), "AAA"),
    ("shadow_observation", ("recorded_at",), []),
    ("shadow_gap", ("missing_symbols",), "AAA"),
    ("shadow_gap", ("missing_symbols",), [{}]),
    ("policy_evaluated", ("event_id",), []),
    ("policy_evaluated", ("result",), None),
    ("policy_evaluated", ("result", "metrics"), []),
    ("policy_evaluated", ("result", "scenario"), 7),
    ("policy_evaluated", ("result", "coverage_warnings"), None),
    ("policy_evaluated", ("result", "fills", 0), []),
    ("shadow_feedback", ("feedback",), []),
    ("shadow_feedback", ("feedback", "receipts"), None),
    ("shadow_feedback", ("feedback", "hypothesis_outcome"), "supported"),
    ("shadow_feedback", ("diagnostics",), None),
    ("shadow_feedback", ("diagnostics", "incumbent"), []),
    ("shadow_feedback", ("diagnostics", "incumbent", "base"), 2),
    ("shadow_feedback", ("diagnostics", "incumbent", "base", "coverage"), None),
))
def test_malformed_nested_structures_fail_closed(event, path, replacement, database, retried_database, tmp_path):
    fixture = retried_database if event == "shadow_gap" else database

    def mutate(original):
        altered = list(original)
        i = next(i for i, (_, kind, _) in enumerate(original) if kind == event)
        seq, kind, raw = original[i]
        payload = json.loads(raw)
        obj = payload
        for key in path[:-1]:
            obj = obj[key]
        obj[path[-1]] = replacement
        altered[i] = (seq, kind, json.dumps(payload))
        return altered

    target = separate_fixture(fixture, tmp_path / "malformed-structure.sqlite3", mutate)
    before = target.read_bytes()
    view = snapshot(target)
    assert target.read_bytes() == before
    assert view["status"] == "mismatch" and view["feedback"] is None and view["comparison"] == []
    assert view["account"] is None
    if path == ("identity", "context"):
        # The actual CLI must produce an ordinary fail-closed artifact, not a traceback.
        out = tmp_path / "report"
        result = cli(target, out)
        assert result.stdout.strip() == "mismatch" and not result.stderr
        assert "Outcome unavailable" in (out / "rsi-bot-replay.html").read_text(encoding="utf-8")
