import json
import subprocess
import sys

import pytest

from scripts.research_replay.paper_trace import intent_for, project_trace


@pytest.fixture
def receipts():
    decision = {"source": "synthetic", "strategy_sha256": "a" * 64, "data_sha256": "b" * 64,
                "data_as_of": "2020-11-10T21:00:00Z", "decided_at": "2020-11-10T21:01:00Z",
                "symbol": "AAA", "signal": "buy", "qty": "2", "previous_feedback_sha256": None}
    intent = intent_for(decision)
    order = {"origin": "synthetic_bot", "client_order_id": intent["client_order_id"], "order_id": "sim-order-1",
             "symbol": "AAA", "side": "buy", "qty": "2", "status": "filled",
             "submitted_at": "2020-11-10T21:02:00Z", "filled_at": "2020-11-10T21:04:00Z",
             "filled_qty": "2", "filled_avg_price": "10.5"}
    fills = [{"fill_id": f"sim-fill-{i}", "order_id": order["order_id"], "filled_at": f"2020-11-10T21:0{i + 2}:00Z",
              "qty": "1", "price": p} for i, p in enumerate(("10", "11"), 1)]
    return decision, order, fills


def test_fill_feedback_and_retry_are_exactly_reconciled(receipts, tmp_path):
    decision, order, fills = receipts
    trace = project_trace(*receipts)
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps({"decision": decision, "order": order, "fills": [fills[1], *fills]}), encoding="utf-8")
    command = [sys.executable, "-m", "scripts.research_replay.paper_trace", str(path)]
    # A fresh process and reordered, repeated delivery both produce the same trace.
    assert trace == json.loads(subprocess.check_output(command))
    assert trace["status"] == "synthetic_filled" and trace["broker_verified"] is False
    assert trace["intent"]["client_order_id"] == order["client_order_id"]
    assert trace["fill_ids"] == ["sim-fill-1", "sim-fill-2"]
    assert trace["feedback"]["signed_share_delta"] == "2"
    assert trace["feedback"]["gross_notional_usd"] == "21"
    assert trace["feedback"]["avg_price"] == "10.5"
    next_decision = decision | {"data_as_of": "2020-11-11T21:00:00Z", "decided_at": "2020-11-11T21:01:00Z",
                                "previous_feedback_sha256": trace["feedback_sha256"]}
    second = intent_for(next_decision, previous_feedback_sha256=trace["feedback_sha256"])
    assert second["client_order_id"] != trace["intent"]["client_order_id"]
    with pytest.raises(ValueError, match="previous feedback"):
        intent_for(next_decision, previous_feedback_sha256="0" * 64)


def test_no_signal_or_pending_order_cannot_produce_feedback(receipts):
    decision, order, fills = receipts
    hold = decision | {"signal": "hold", "qty": "0"}
    assert project_trace(hold, None, [])["status"] == "no_signal"
    with pytest.raises(ValueError, match="hold decision"):
        project_trace(hold, order, fills)
    assert project_trace(decision, None, [])["status"] == "awaiting_order"
    with pytest.raises(ValueError, match="fills require an order"):
        project_trace(decision, None, fills)
    pending = order | {"status": "pending", "filled_at": None, "filled_qty": "0", "filled_avg_price": None}
    assert project_trace(decision, pending, [])["feedback"] is None
    partial = order | {"status": "partially_filled", "filled_at": fills[0]["filled_at"],
                       "filled_qty": "1", "filled_avg_price": "10"}
    report = project_trace(decision, partial, fills[:1])
    assert report["fill_ids"] == ["sim-fill-1"] and report["feedback"] is None


@pytest.mark.parametrize(("record", "field", "replacement", "error"), [
    ("decision", "source", "alpaca_paper", "only synthetic"),
    ("decision", "data_as_of", "2020-11-10T22:00:00Z", "future data"),
    ("order", "origin", "manual", "manual and broker orders"),
    ("order", "client_order_id", "forged-intent", "does not match"),
    ("order", "filled_qty", "1", "quantity does not reconcile"),
    ("order", "filled_avg_price", "10", "price or time does not reconcile"),
    ("order", "filled_at", "2020-11-10T21:03:00Z", "price or time does not reconcile"),
    ("fill", "order_id", "sim-order-2", "does not match"),
    ("fill", "filled_at", "2020-11-10T21:01:00Z", "precedes order"),
])
def test_bad_receipts_never_establish_execution(receipts, record, field, replacement, error):
    decision, order, fills = receipts
    {"decision": decision, "order": order, "fill": fills[0]}[record][field] = replacement
    with pytest.raises(ValueError, match=error):
        project_trace(decision, order, fills)


def test_conflicting_retry_fails_closed(receipts):
    decision, order, fills = receipts
    with pytest.raises(ValueError, match="conflicting duplicate fill"):
        project_trace(decision, order, fills + [fills[0] | {"price": "99"}])
