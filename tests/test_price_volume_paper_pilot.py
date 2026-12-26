"""Synthetic Alpaca-shaped fixtures only; no market connection or order was made."""

import json
import subprocess
import sys
from copy import deepcopy
from datetime import date, datetime, time, timedelta

import pytest

from core.price_volume_paper_pilot import NY, PAPER, SOURCE, SYNTHETIC, project, specification
from scripts.research_replay.generate import generate
from scripts.research_replay.render import paper_pilot_section


def sessions():
    day = date(2025, 1, 2)
    values = []
    # Synthetic weekday calendar with a holiday gap and a named early close.
    while len(values) < 222:
        if day.weekday() < 5 and day != date(2025, 7, 4):
            close = 13 if day == date(2025, 7, 3) else 16
            values.append({
                "date": day.isoformat(),
                "open": datetime.combine(day, time(9, 30), NY).isoformat(),
                "close": datetime.combine(day, time(close), NY).isoformat(),
            })
        day += timedelta(days=1)
    return values


def ts(session, key, seconds=0):
    return (datetime.fromisoformat(session[key]) + timedelta(seconds=seconds)).isoformat()


def plan():
    spec = specification()
    return {"pilot_id": "synthetic-pilot", "account_ref": "synthetic-no-account", "evidence_mode": SYNTHETIC,
            "cohort": ["AAA", "BBB"], "max_limit_usd": "109.99",
            "source_sha256": spec["source_sha256"], "strategy_sha256": spec["strategy_sha256"]}


def position(symbol, qty):
    return {"symbol": symbol, "qty": str(qty), "side": "long", "asset_class": "us_equity",
            "asset_id": f"synth-asset-{symbol}"}


def account(at, positions=None, open_orders=None, *, mode=SYNTHETIC):
    return {"evidence_mode": mode, "account_ref": "synthetic-no-account", "observed_at": at,
            "positions": [position(symbol, qty) for symbol, qty in (positions or {}).items()],
            "open_order_ids": open_orders or []}


def rolling_tape(calendar, signal_prices):
    bars = {symbol: {} for symbol in ("SPY", "AAA", "BBB")}
    for index, session in enumerate(calendar):
        day = session["date"]
        stamp = datetime.combine(date.fromisoformat(day), time(), NY).isoformat()
        for symbol, prices in bars.items():
            special = signal_prices.get(index, {})
            price = special.get(symbol, 100)
            prices[day] = {"t": stamp, "o": price, "h": price + 0.5, "l": price - 0.5, "c": price,
                           "v": 1600 if symbol in special else 1000}
    return bars


def decision(window, positions=None, regime_on=True, signals=True, tape=None, *, mode=SYNTHETIC):
    cutoff = window[-2]
    captured = ts(cutoff, "close", 1801)
    snapshot = ts(cutoff, "close", 1810)
    if tape is None:
        prices = {"SPY": 101} if regime_on else {}
        if signals:
            prices |= {"AAA": 110.125, "BBB": 104}
        tape = rolling_tape(window, {len(window) - 2: prices})
    bars = {symbol: [deepcopy(prices[row["date"]]) for row in window[:-1]] for symbol, prices in tape.items()}
    return {
        "kind": "decision", "decided_at": ts(cutoff, "close", 1811),
        "market": {"source": SOURCE.copy(), "evidence_mode": mode, "captured_at": captured,
                   "sessions": deepcopy(window), "bars": bars},
        "account": account(snapshot, positions, mode=mode),
    }

def _build_chain(mode):
    calendar = sessions()
    tape = rolling_tape(calendar, {219: {"SPY": 101, "AAA": 110.125, "BBB": 104},
                                   220: {"SPY": 102, "AAA": 112.25, "BBB": 106}})
    first, trade = decision(calendar[:221], tape=tape, mode=mode), calendar[220]
    document = {"plan": plan() | {"evidence_mode": mode}, "events": [first]}
    projected = project(document)
    preview = projected["intent_preview"]
    args = preview["order"]
    approved = {"kind": "approval", "intent_sha256": preview["intent_sha256"],
                "owner_approval_ref": "synthetic-only-signoff", "approved_at": ts(trade, "open", -300),
                "expires_at": preview["expires_at"]}
    reserved = {"kind": "reserve_attempt", "intent_sha256": preview["intent_sha256"],
                "reserved_at": ts(trade, "open", 10), "account": account(ts(trade, "open", 1), mode=mode),
                "client_lookup": {"result": "not_found", "observed_at": ts(trade, "open", 5),
                                  "client_order_id": args["client_order_id"]}}
    row = {"id": "synth-order", "client_order_id": args["client_order_id"], "symbol": args["symbol"], "side": "buy",
           "qty": "1.0", "type": "limit", "order_type": "limit", "time_in_force": "day", "order_class": "",
           "limit_price": args["limit_price"], "extended_hours": False, "status": "filled",
           "filled_qty": "1", "filled_avg_price": "108.0000", "asset_class": "us_equity",
           "asset_id": "synth-asset-AAA", "created_at": ts(trade, "open", 11),
           "submitted_at": ts(trade, "open", 11), "filled_at": ts(trade, "open", 20),
           "updated_at": ts(trade, "open", 20), "replaces": None, "replaced_by": None,
           "replaced_at": None, "canceled_at": None, "expired_at": None, "failed_at": None,
           "notional": None, "legs": None}
    fill = {"activity_type": "FILL", "id": "synth-fill", "order_id": row["id"], "symbol": args["symbol"],
            "side": "buy", "type": "fill", "transaction_time": ts(trade, "open", 19),
            "qty": "1.00000", "price": "108", "cum_qty": "1", "leaves_qty": "0"}
    query = {"activity_type": "FILL", "direction": "asc", "page_size": 1,
             "after": ts(trade, "open", -1), "until": ts(trade, "open", 30),
             "pages": [{"page_token": None, "rows": [fill]}, {"page_token": fill["id"], "rows": []}]}
    receipt = {"kind": "receipt", "intent_sha256": preview["intent_sha256"],
               "order_by_client_id": row, "order_by_id": deepcopy(row),
               "fill_query": query, "account": account(ts(trade, "open", 30), {"AAA": 1}, mode=mode)}
    followup = decision(calendar[1:], {"AAA": 1}, tape=tape, mode=mode)
    return document, projected, approved, reserved, receipt, followup


@pytest.fixture
def chain():
    return _build_chain(SYNTHETIC)


def test_positive_exact_preview_approval_reconciled_feedback_and_fresh_decision(chain):
    doc, pre, approval, reserve, receipt, followup = chain
    preview = pre["intent_preview"]
    assert pre["status"] == "awaiting_exact_owner_approval"
    assert preview["order"] == {
        "symbol": "AAA", "side": "buy", "qty": "1", "type": "limit", "limit_price": "109.99",
        "time_in_force": "day", "extended_hours": False,
        "client_order_id": preview["order"]["client_order_id"],
    }
    assert preview["evidence_mode"] == SYNTHETIC and len(preview["order"]["client_order_id"]) <= 48
    assert preview["order"]["client_order_id"].startswith("rsi-pp-")
    assert project(doc) == project(json.loads(json.dumps(doc)))
    doc["events"] += [approval]
    assert project(doc)["status"] == "approved_not_dispatched"
    doc["events"] += [reserve]
    reserved = project(doc)
    assert reserved["status"] == "reserved_reconcile_only"
    assert reserved["reserved_client_order_id"] == preview["order"]["client_order_id"]
    assert reserved["transport"] == "none" and reserved["feedback"] is None
    doc["events"] += [receipt]
    full = project(doc)
    assert full["status"] == "fill_reconciled"
    assert full["feedback"]["broker_authenticated"] is False
    assert full["feedback"]["performance_evidence"] is False
    assert full["feedback"]["weighted_fill_price"] == "108"
    assert full["feedback"]["evidence_grade"] == "synthetic_fixture"
    assert full["feedback"]["holdings"] == {"AAA": {"asset_id": "synth-asset-AAA", "qty": "1"}}
    for symbol, bars in doc["events"][0]["market"]["bars"].items():
        assert bars[1:] == followup["market"]["bars"][symbol][:-1]
    counterfactual = deepcopy(followup)
    counterfactual["account"]["positions"] = []
    assert project({"plan": doc["plan"], "events": [counterfactual]})["decision"]["selected"] == "AAA"
    doc["events"] += [deepcopy(receipt), followup]
    after = project(doc)
    assert after["status"] == "follow_up_observed"
    assert after["decision"]["previous_feedback_sha256"] == full["feedback"]["feedback_sha256"]
    assert after["decision"]["selected"] == "BBB"   # Stronger candidate AAA is now held.
    assert after["decision"]["action"] == "hold" and after["intent_preview"] is None
    doc["events"].remove(receipt)
    assert project(doc) == after


@pytest.mark.parametrize("case", ["regime_off", "no_breakout", "held", "threshold", "low_volume"])
def test_no_signal_or_held_instrument_cannot_be_approved(case):
    docs = {"plan": plan(), "events": [decision(sessions()[:221], {"AAA": 1, "BBB": 2} if case == "held" else None,
                                                        regime_on=case != "regime_off",
                                                        signals=case != "no_breakout")]}
    market = docs["events"][0]["market"]
    if case in ("threshold", "low_volume"):
        for symbol in ["AAA", "BBB"]:
            market["bars"][symbol][-1]["v"] = 1499 if case == "low_volume" else 1500
    result = project(docs)
    assert result["decision"]["regime_on"] == (case != "regime_off")
    if case == "threshold":
        assert result["intent_preview"]["order"]["symbol"] == "AAA"
    else:
        assert result["status"] == "hold" and result["intent_preview"] is None
        assert result["feedback"] is None
        docs["events"].append({"kind": "approval"})
        with pytest.raises(ValueError, match="no pending"):
            project(docs)


@pytest.mark.parametrize("case", ["gap", "duplicate", "nonfinal", "stale_feed", "cohort", "calendar",
                                  "source_digest", "account_orders", "mixed_mode"])
def test_market_and_plan_fail_closed(case, chain):
    doc, *_ = chain
    first = doc["events"][0]
    market = first["market"]
    if case == "gap":
        market["bars"]["AAA"].pop(-20)
    elif case == "duplicate":
        market["bars"]["AAA"][50] = market["bars"]["AAA"][49]
    elif case == "nonfinal":
        market["captured_at"] = ts(market["sessions"][-2], "close", 1799)
    elif case == "stale_feed":
        market["source"]["feed"] = "sip"
    elif case == "cohort":
        doc["plan"]["cohort"] = ["AAA", "SPY"]
    elif case == "calendar":
        market["sessions"][-2] = market["sessions"][-3]
    elif case == "source_digest":
        doc["plan"]["source_sha256"] = "wrong"
    elif case == "account_orders":
        first["account"]["open_order_ids"] = ["unknown-existing-order"]
    elif case == "mixed_mode":
        doc["plan"]["evidence_mode"] = PAPER
    with pytest.raises(ValueError):
        project(doc)


@pytest.mark.parametrize("case", ["no_approval", "wrong_hash", "expiry", "after_close", "before_open",
                                  "retry", "uncertain_lookup", "filled_lookup", "changed_holdings", "stale"])
def test_attempt_is_no_default_and_never_retried(case, chain):
    doc, _, approval, reserve, *_ = chain
    if case != "no_approval":
        doc["events"] += [approval]
    if case == "wrong_hash":
        approval["intent_sha256"] = "other"
    elif case == "expiry":
        approval["expires_at"] = reserve["reserved_at"]
    elif case == "after_close":
        reserve["reserved_at"] = doc["events"][0]["market"]["sessions"][-1]["close"]
    elif case == "before_open":
        reserve["reserved_at"] = ts(doc["events"][0]["market"]["sessions"][-1], "open", -1)
    elif case in ("uncertain_lookup", "filled_lookup"):
        reserve["client_lookup"]["result"] = "timeout" if case == "uncertain_lookup" else "found"
    elif case == "changed_holdings":
        reserve["account"]["positions"] = [position("AAA", 1)]
    elif case == "stale":
        reserve["account"]["observed_at"] = ts(doc["events"][0]["market"]["sessions"][-1], "open", -70)
    doc["events"] += [reserve]
    if case == "retry":
        doc["events"] += [deepcopy(reserve)]
    with pytest.raises(ValueError):
        project(doc)


@pytest.mark.parametrize("case", ["unknown", "pending", "partial", "replaced", "order_id", "client_id", "symbol", "side",
                                  "adjusted_limit", "extended", "early_fill", "late_submit", "after_holdings", "extra_delta",
                                  "missing_fill", "wrong_fill_id", "over_limit", "wrong_average", "partial_activity",
                                  "incomplete_pages", "late_query", "external_fill", "conflicting_fill", "wrong_cursor",
                                  "short_position", "wrong_position_asset", "missing_position_side", "non_stock_position",
                                  "wrong_order_asset", "canceled", "expired", "failed", "missing_cancel_status",
                                  "contradictory_created", "contradictory_updated", "submicrosecond_early_fill"])
def test_receipt_requires_complete_consistent_full_fill(case, chain):
    doc, _, approval, reserve, receipt, _ = chain
    order = receipt["order_by_id"]
    page = receipt["fill_query"]["pages"][0]
    fill = page["rows"][0]
    query = receipt["fill_query"]
    if case in ("unknown", "pending", "partial"):
        order["status"] = {"unknown": "unknown", "pending": "pending_new", "partial": "partially_filled"}[case]
    elif case == "replaced":
        order["replaces"] = "old-native-order"
    elif case == "order_id":
        order["id"] = "another-order"
    elif case == "client_id":
        order["client_order_id"] = "another-client"
    elif case == "symbol":
        order["symbol"] = "BBB"
    elif case == "side":
        order["side"] = "sell"
    elif case == "adjusted_limit":
        order["limit_price"] = "106"
    elif case == "extended":
        order["extended_hours"] = True
    elif case == "early_fill":
        fill["transaction_time"] = reserve["account"]["observed_at"]
    elif case == "late_submit":
        order["submitted_at"] = approval["expires_at"]
    elif case == "after_holdings":
        receipt["account"]["positions"] = []
    elif case == "extra_delta":
        receipt["account"]["positions"].append(position("BBB", 1))
    elif case == "missing_fill":
        page["rows"].clear()
    elif case == "wrong_fill_id":
        fill["order_id"] = "wrong-native-id"
    elif case == "over_limit":
        fill["price"] = "115"
    elif case == "wrong_average":
        order["filled_avg_price"] = receipt["order_by_client_id"]["filled_avg_price"] = "105"
    elif case == "partial_activity":
        fill.update(qty="0.4", cum_qty="0.4", leaves_qty="0.6", type="partial_fill")
    elif case == "incomplete_pages":
        query["pages"].pop()
    elif case == "late_query":
        query["after"] = order["submitted_at"]
    elif case in ("external_fill", "conflicting_fill"):
        query["page_size"] = 2
        page["rows"].append({**fill, "price": "107"} if case == "conflicting_fill"
                            else {**fill, "id": "another-fill", "order_id": "another-order"})
        query["pages"][-1]["page_token"] = page["rows"][-1]["id"]
    elif case == "wrong_cursor":
        query["pages"][-1]["page_token"] = "wrong-id"
    elif case in ("short_position", "wrong_position_asset", "missing_position_side", "non_stock_position"):
        pos = receipt["account"]["positions"][0]
        if case == "missing_position_side":
            del pos["side"]
        else:
            key, value = {"short_position": ("side", "short"), "wrong_position_asset": ("asset_id", "not-the-order-asset"),
                          "non_stock_position": ("asset_class", "crypto")}[case]
            pos[key] = value
    elif case == "wrong_order_asset":
        order["asset_id"] = "wrong-asset-id"
    elif case in ("canceled", "expired", "failed"):
        for lookup in (order, receipt["order_by_client_id"]):
            lookup[f"{case}_at"] = lookup["filled_at"]
    elif case == "missing_cancel_status":
        del order["canceled_at"]
    elif case == "contradictory_created":
        order["created_at"] = reserve["account"]["observed_at"]
    elif case == "contradictory_updated":
        order["updated_at"] = ts(doc["events"][0]["market"]["sessions"][-1], "open", 21)
    elif case == "submicrosecond_early_fill":
        instant = order["submitted_at"]
        for lookup in (order, receipt["order_by_client_id"]):
            lookup["submitted_at"] = _fraction(instant, "000000007")
        fill["transaction_time"] = _fraction(instant, "000000006")
    doc["events"] += [approval, reserve, receipt]
    with pytest.raises(ValueError):
        project(doc)


def test_exact_duplicate_fill_activity_is_idempotent(chain):
    doc, _, approval, reserve, receipt, _ = chain
    doc["events"] += [approval, reserve, receipt]
    original = project(doc)
    receipt["fill_query"]["page_size"] = 2
    receipt["fill_query"]["pages"][0]["rows"].append(deepcopy(receipt["fill_query"]["pages"][0]["rows"][0]))
    result = project(doc)
    assert result["feedback"]["fill_ids"] == original["feedback"]["fill_ids"]
    assert result["feedback"]["weighted_fill_price"] == original["feedback"]["weighted_fill_price"]
    receipt["order_by_id"]["filled_qty"] = "0.5"
    conflicting = deepcopy(receipt)
    receipt["order_by_id"]["filled_qty"] = "1"
    doc["events"].append(conflicting)
    with pytest.raises(ValueError, match="conflicting receipt"):
        project(doc)


def test_paged_full_quantity_weighted_fill(chain):
    doc, _, approval, reserve, receipt, _ = chain
    query = receipt["fill_query"]
    q1 = query["pages"][0]["rows"][0]
    q1.update(type="partial_fill", qty="0.25", cum_qty="0.25", leaves_qty="0.75", price="105")
    q2 = {**q1, "id": "synth-other-fill", "type": "fill", "qty": "0.75", "cum_qty": "1", "leaves_qty": "0",
          "price": "109", "transaction_time": receipt["order_by_client_id"]["filled_at"]}
    query["pages"][-1]["rows"] = [q2]
    query["pages"] += [{"page_token": q2["id"], "rows": []}]
    doc["events"] += [approval, reserve, receipt]
    result = project(doc)["feedback"]
    assert result["fill_ids"] == [q1["id"], q2["id"]]
    assert result["weighted_fill_price"] == "108"


def test_hold_or_unresolved_decision_cannot_fabricate_feedback_or_fork(chain):
    doc, _, approval, reserve, receipt, followup = chain
    doc["events"] += [receipt]
    with pytest.raises(ValueError, match="no bound attempt"):
        project(doc)
    doc["events"][-1:] = [approval, reserve, followup]
    with pytest.raises(ValueError, match="unresolved"):
        project(doc)
    doc["events"][-1:] = [receipt, followup]
    followup["account"]["positions"] = []
    with pytest.raises(ValueError, match="holdings disagree"):
        project(doc)


def test_module_cli_replays_from_json_and_rejects_duplicate_keys(chain):
    doc, _, approval, reserve, receipt, followup = chain
    doc["events"] += [approval, reserve, receipt, followup]
    result = subprocess.run(
        [sys.executable, "-m", "core.price_volume_paper_pilot", "project"],
        input=json.dumps(doc), text=True, capture_output=True, check=True,
    )
    assert json.loads(result.stdout)["status"] == "follow_up_observed"
    malformed = subprocess.run(
        [sys.executable, "-m", "core.price_volume_paper_pilot", "project"],
        input='{"plan":{}, "plan":{}}', text=True, capture_output=True,
    )
    assert malformed.returncode == 2 and "duplicate JSON keys" in malformed.stderr


def _fraction(timestamp, fraction):
    return timestamp[:-6] + "." + fraction + timestamp[-6:]


def test_native_broker_nanoseconds_are_preserved_and_same_microsecond_facts_are_ordered(chain):
    doc, _, approval, reserve, receipt, _ = chain
    for order in (receipt["order_by_id"], receipt["order_by_client_id"]):
        instant = order["submitted_at"]
        order["submitted_at"] = _fraction(instant, "000000007")
        order["created_at"] = _fraction(instant, "000000008")
        order["filled_at"] = _fraction(instant, "000000009")
        order["updated_at"] = _fraction(instant, "000000010")
    fill = receipt["fill_query"]["pages"][0]["rows"][0]
    fill["transaction_time"] = _fraction(instant, "000000008")
    doc["events"] += [approval, reserve, receipt]
    result = project(doc)
    assert result["feedback"]["filled_at"].endswith(".000000009+00:00")


def test_client_id_stable_for_pilot_across_a_fresh_snapshot_but_old_approval_cannot_transfer(chain):
    initial_doc, initial, approval, reserve, *_ = chain
    altered_doc = deepcopy(initial_doc)
    current = altered_doc["events"][0]
    cutoff = current["market"]["sessions"][-2]
    current["market"]["captured_at"] = ts(cutoff, "close", 1802)
    current["account"]["observed_at"] = ts(cutoff, "close", 1811)
    current["decided_at"] = ts(cutoff, "close", 1812)
    altered = project(altered_doc)
    assert altered["decision"]["decision_sha256"] != initial["decision"]["decision_sha256"]
    assert altered["intent_preview"]["order"]["client_order_id"] == initial["intent_preview"]["order"]["client_order_id"]
    assert altered["intent_preview"]["intent_sha256"] != initial["intent_preview"]["intent_sha256"]
    another = deepcopy(altered_doc)
    another["plan"]["pilot_id"] = "different-synthetic-pilot"
    assert project(another)["intent_preview"]["order"]["client_order_id"] != initial["intent_preview"]["order"]["client_order_id"]
    altered_doc["events"] += [approval]
    with pytest.raises(ValueError, match="exact preview"):
        project(altered_doc)
    initial_doc["events"] += [approval, reserve, current]
    with pytest.raises(ValueError, match="unresolved"):
        project(initial_doc)


def _journal(path, document):
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_same_dashboard_supports_synthetic_pilot_without_altering_the_replay(tmp_path, chain):
    doc, _, approval, reserve, receipt, followup = chain
    doc["events"] += [approval, reserve, receipt, followup]
    journal = _journal(tmp_path / "pilot.json", doc)
    before = journal.read_bytes()
    db = generate(tmp_path / "fixture")
    results = {}
    for directory in ("old", "left", "right"):
        target = tmp_path / directory
        args = [sys.executable, "-m", "scripts.research_replay.render", str(db), str(target)]
        if directory != "old":
            args += ["--paper-pilot", str(journal)]
        run = subprocess.run(args, capture_output=True, text=True, check=True)
        assert run.stdout.strip() == "settled"
        results[directory] = ((target / "rsi-bot-replay.html").read_text("utf-8"), (target / "view.json").read_bytes())
    original, merged = results["old"][0], results["left"][0]
    card = paper_pilot_section(journal)
    assert journal.read_bytes() == before
    assert results["left"] == results["right"]
    assert merged.replace(card, "", 1) == original and results["old"][1] == results["left"][1]
    assert "Alpaca PAPER pilot" not in original and "P0/base replay ledger" in merged
    assert all(expected in card for expected in (
        "Synthetic pilot fixture", "AAA qualified", "Exact approval recorded",
        "Full fill reconciled", "one share at $108", "+1 share", "BBB observed", "no second intent",
    ))
    assert not any(private in card for private in (
        "synth-order", "synth-fill", "synth-asset", "synthetic-no-account",
        "synthetic-only-signoff", "rsi-pp-", "<script", "<form", "<button", "http://",
    ))


def test_dashboard_labels_caller_attested_shape_not_broker_authenticated(tmp_path):
    # Entirely synthetic test rows exercising the caller-attested presentation branch.
    doc, _, approval, reserve, receipt, followup = _build_chain(PAPER)
    doc["events"] += [approval, reserve, receipt, followup]
    card = paper_pilot_section(_journal(tmp_path / "fake-paper-shape.json", doc))
    assert "Caller-attested paper evidence: not broker-authenticated" in card
    assert "Supplied evidence" in card or "Full fill reconciled" in card
    assert "Synthetic pilot fixture" not in card
    assert "synth-order" not in card and "synthetic-no-account" not in card


@pytest.mark.parametrize("case", ["preview", "pending", "hold", "mismatch", "raw_projection", "missing"])
def test_dashboard_withholds_unreconciled_or_unsafe_input(case, chain, tmp_path):
    doc, pre, approval, reserve, receipt, _ = chain
    if case in ("pending", "mismatch"):
        doc["events"] += [approval, reserve]
    if case == "mismatch":
        receipt["order_by_id"]["symbol"] = "<script>untrusted-account</script>"
        doc["events"] += [receipt]
    if case == "hold":
        doc["events"] = [decision(sessions()[:221], signals=False)]
    path = tmp_path / "input.json"
    if case != "missing":
        _journal(path, pre if case == "raw_projection" else doc)
    card = paper_pilot_section(path)
    assert "withheld" in card.lower()
    assert "Full fill reconciled" not in card and "one share at $108" not in card
    assert "untrusted-account" not in card and "synth-order" not in card
    if case == "pending":
        assert "Broker status unconfirmed" in card
    elif case == "hold":
        assert "No order intent" in card
    elif case == "preview":
        assert "No approval or order evidence" in card
    else:
        assert "Pilot input unavailable or rejected" in card


def _retire(preview, checked_at=None):
    return {"kind": "retire_expired_preview", "intent_sha256": preview["intent_sha256"],
            "checked_at": checked_at or preview["expires_at"]}


def test_same_ledger_retires_only_expired_unapproved_preview_and_requires_fresh_approval(chain, tmp_path):
    doc, initial, approval, _, _, next_decision = chain
    preview = initial["intent_preview"]
    doc["events"].append(_retire(preview))
    retired = project(doc)
    assert retired["status"] == "preview_expired" and retired["intent_preview"] is None and retired["feedback"] is None
    assert "Expired unapproved preview retired" in paper_pilot_section(_journal(tmp_path / "retired.json", doc))
    next_decision["account"]["positions"] = []
    doc["events"].append(next_decision)
    next_preview = project(doc)["intent_preview"]
    assert next_preview["order"]["client_order_id"] == preview["order"]["client_order_id"]
    assert next_preview["intent_sha256"] != preview["intent_sha256"]
    with pytest.raises(ValueError, match="exact preview"):
        project(doc | {"events": doc["events"] + [approval]})
    new_approval = approval | {
        "intent_sha256": next_preview["intent_sha256"], "expires_at": next_preview["expires_at"],
        "approved_at": ts(next_decision["market"]["sessions"][-1], "open", -300),
    }
    assert project(doc | {"events": doc["events"] + [new_approval]})["status"] == "approved_not_dispatched"


@pytest.mark.parametrize("case", ["early", "mismatched", "already_approved", "already_reserved", "backdated"])
def test_retiring_a_preview_never_erases_approval_reservation_or_time_history(case, chain):
    doc, initial, approval, reserve, _, followup = chain
    preview = initial["intent_preview"]
    event = _retire(preview)
    if case == "early":
        event["checked_at"] = approval["approved_at"]
    elif case == "mismatched":
        event["intent_sha256"] = "wrong-preview"
    elif case == "already_approved":
        doc["events"] += [approval]
    elif case == "already_reserved":
        doc["events"] += [approval, reserve]
    elif case == "backdated":
        event["checked_at"] = ts(followup["market"]["sessions"][-1], "open", -300)
    doc["events"].append(event)
    if case == "backdated":
        followup["account"]["positions"] = []
        doc["events"].append(followup)
    with pytest.raises(ValueError, match="retire|retirement|predates"):
        project(doc)


@pytest.mark.parametrize(("key", "value"), [
    ("advanced_instructions", {"algorithm": "DMA", "destination": "NYSE", "display_qty": "1"}),
    ("algorithm", "TWAP"), ("routing", "outside"), ("stop_price", "106"),
    ("trail_price", "1"), ("trail_percent", "1"), ("hwm", "108"),
    ("stop_loss_limit_price", "106"), ("take_profit_limit_price", "110"),
    ("take_profit", {"limit_price": "110"}), ("stop_loss", {"stop_price": "106"}),
    ("position_intent", "buy_to_close"),
])
def test_plain_limit_rejects_recognized_incompatible_native_order_extras(key, value, chain):
    doc, _, approval, reserve, receipt, _ = chain
    receipt["order_by_id"][key] = value
    doc["events"] += [approval, reserve, receipt]
    with pytest.raises(ValueError, match="execution facts incompatible"):
        project(doc)
    receipt["order_by_client_id"][key] = value
    with pytest.raises(ValueError, match="execution facts incompatible"):
        project(doc)


def test_native_plain_limit_accepts_absent_and_null_compatible_extras(chain):
    doc, _, approval, reserve, receipt, _ = chain
    receipt["order_by_id"].update(advanced_instructions=None, stop_price=None, trail_price=None, trail_percent=None,
                                  position_intent="buy_to_open")
    doc["events"] += [approval, reserve, receipt]
    assert project(doc)["status"] == "fill_reconciled"


def test_followup_cannot_relabel_the_prior_fill_session_as_an_early_close(chain):
    doc, _, approval, reserve, receipt, followup = chain
    trade_session = followup["market"]["sessions"][-2]
    fill_time = ts(trade_session, "close", -3600)
    after = ts(trade_session, "close", -3540)
    for key in ("order_by_client_id", "order_by_id"):
        receipt[key].update(filled_at=fill_time, updated_at=fill_time)
    receipt["fill_query"]["pages"][0]["rows"][0]["transaction_time"] = fill_time
    receipt["fill_query"]["until"] = receipt["account"]["observed_at"] = after
    doc["events"] += [approval, reserve, receipt]
    assert project(doc)["status"] == "fill_reconciled"
    trade_session["close"] = ts(trade_session, "close", -10800)
    doc["events"].append(followup)
    with pytest.raises(ValueError, match="exchange session facts contradict"):
        project(doc)


def test_matching_calendar_early_close_allows_split_adjusted_overlap_restatement():
    calendar = sessions()
    trade = calendar[220]
    trade["close"] = ts(trade, "close", -10800)
    tape = rolling_tape(calendar, {219: {"SPY": 101}, 220: {"SPY": 102}})
    first, followup = decision(calendar[:221], tape=tape), decision(calendar[1:], tape=tape)
    for key in ("o", "h", "l", "c"):
        followup["market"]["bars"]["AAA"][0][key] /= 2
    result = project({"plan": plan(), "events": [first, followup]})
    assert result["status"] == "hold" and result["decision"]["previous_decision_sha256"]
    assert result["decision"]["signal_date"] == trade["date"]


@pytest.mark.parametrize("kind", ["omit_signal_day", "insert_known_holiday"])
def test_followup_preserves_all_session_dates_within_previously_observed_calendar_ranges(kind, chain):
    doc, _, approval, reserve, receipt, followup = chain
    first = doc["events"][0]["market"]
    next_market = followup["market"]
    positive = doc | {"events": doc["events"] + [approval, reserve, receipt, followup]}
    assert project(positive)["status"] == "follow_up_observed"
    if kind == "omit_signal_day":
        # Keep the expected length but remove the known signal day everywhere, substituting an older day.
        missing = first["sessions"][-2]["date"]
        index = next(i for i, row in enumerate(next_market["sessions"]) if row["date"] == missing)
        next_market["sessions"].pop(index)
        next_market["sessions"].insert(0, deepcopy(first["sessions"][0]))
        for symbol, bars in next_market["bars"].items():
            bars.pop(index)
            bars.insert(0, deepcopy(first["bars"][symbol][0]))
    else:
        # Natural roll-off is allowed; pretending an explicitly covered holiday had a session is not.
        holiday = date(2025, 7, 4)
        next_market["sessions"].pop(0)
        index = next(i for i, row in enumerate(next_market["sessions"]) if row["date"] > holiday.isoformat())
        next_market["sessions"].insert(index, {
            "date": holiday.isoformat(), "open": datetime.combine(holiday, time(9, 30), NY).isoformat(),
            "close": datetime.combine(holiday, time(16), NY).isoformat(),
        })
        for bars in next_market["bars"].values():
            bars.pop(0)
            bars.insert(index, {**bars[index - 1], "t": datetime.combine(holiday, time(), NY).isoformat()})
    assert len(next_market["sessions"]) == 221
    assert all(len(bars) == 220 for bars in next_market["bars"].values())
    with pytest.raises(ValueError, match="exchange session facts contradict"):
        project(positive)


@pytest.mark.parametrize(("key", "value"), [("group_id", "not-a-simple-order"), ("group_role", "parent")])
def test_simple_limit_rejects_native_group_membership_in_either_readback(key, value, chain):
    doc, _, approval, reserve, receipt, _ = chain
    doc["events"] += [approval, reserve, receipt]
    # An order can have order_class=simple while carrying incompatible group metadata.
    receipt["order_by_client_id"][key] = value
    with pytest.raises(ValueError, match="execution facts incompatible"):
        project(doc)
    del receipt["order_by_client_id"][key]
    receipt["order_by_id"][key] = value
    with pytest.raises(ValueError, match="execution facts incompatible"):
        project(doc)


@pytest.mark.parametrize("case", ["before_fill", "submicro_before_fill", "disagree", "agree", "only_one", "null"])
def test_native_expiry_never_precedes_fill_and_known_expiry_facts_agree(case, chain):
    doc, _, approval, reserve, receipt, _ = chain
    trade = doc["events"][0]["market"]["sessions"][-1]
    client, broker = receipt["order_by_client_id"], receipt["order_by_id"]
    doc["events"] += [approval, reserve, receipt]
    client.update(group_id=None, group_role=None, expires_at=ts(trade, "close"))
    broker.update(expires_at=ts(trade, "close"))
    if case == "before_fill":
        broker["expires_at"] = ts(trade, "open", 19)
    elif case == "submicro_before_fill":
        fill_start = ts(trade, "open", 20)
        for order in (client, broker):
            order["filled_at"] = order["updated_at"] = _fraction(fill_start, "000000009")
            order["expires_at"] = _fraction(fill_start, "000000008")
    elif case == "disagree":
        broker["expires_at"] = ts(trade, "close", -10)
    elif case == "only_one":
        del broker["expires_at"]
    elif case == "null":
        client["expires_at"] = broker["expires_at"] = None
    if case in ("before_fill", "submicro_before_fill", "disagree"):
        with pytest.raises(ValueError, match="reported expiry|lookups disagree"):
            project(doc)
    else:
        assert project(doc)["status"] == "fill_reconciled"


@pytest.mark.parametrize(("changed", "value"), [
    ("symbol", None), ("symbol", "aaa"), ("symbol", "BBB "), ("order_id", None), ("order_id", ""),
    ("id", " bad"), ("side", None), ("side", "BUY"), ("qty", "0"), ("qty", "NaN"),
    ("price", "-1"), ("cum_qty", "0.5"), ("leaves_qty", "-1"), ("type", "pending"),
    ("type", "partial_fill"), ("order_status", "canceled"), ("activity_type", "TRANS"),
    ("transaction_time", None),
])
def test_all_other_order_activity_rows_are_validated_before_symbol_filtering(changed, value, chain):
    doc, _, approval, reserve, receipt, _ = chain
    query = receipt["fill_query"]
    row = query["pages"][0]["rows"][0]
    unrelated = {**row, "id": "other-fill", "order_id": "other-order", "symbol": "BBB", "side": "sell",
                 "order_status": "filled"}
    unrelated[changed] = value
    query["page_size"] = 2
    query["pages"][0]["rows"].append(unrelated)
    query["pages"][-1]["page_token"] = unrelated["id"]
    doc["events"] += [approval, reserve, receipt]
    with pytest.raises(ValueError):
        project(doc)


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_valid_other_symbol_fills_are_ignored_but_valid_other_target_order_is_rejected(side, chain):
    doc, _, approval, reserve, receipt, _ = chain
    query = receipt["fill_query"]
    row = query["pages"][0]["rows"][0]
    unrelated = {**row, "id": "other-fill", "order_id": "other-order", "symbol": "BBB", "side": side,
                 "qty": "2", "cum_qty": "2", "order_status": "filled"}
    # A complete second page with valid unrelated activity; the last token still binds to the last activity.
    query["pages"][-1]["rows"] = [unrelated]
    query["pages"].append({"page_token": unrelated["id"], "rows": []})
    doc["events"] += [approval, reserve, receipt]
    result = project(doc)
    assert result["status"] == "fill_reconciled"
    assert result["feedback"]["fill_ids"] == [row["id"]]
    assert result["feedback"]["weighted_fill_price"] == "108"
    unrelated["symbol"] = row["symbol"]
    with pytest.raises(ValueError, match="additional order filled for the target symbol"):
        project(doc)
