"""Validate an offline synthetic idea-to-fill trace, never an account or broker client."""

from __future__ import annotations

from argparse import ArgumentParser
from datetime import datetime
from decimal import Decimal, localcontext
import json
from pathlib import Path
import re
from typing import Any

from core.price_volume_agents import canonical_json_bytes, content_hash

DECISION = {"source", "strategy_sha256", "data_sha256", "data_as_of", "decided_at", "symbol", "signal",
            "qty", "previous_feedback_sha256"}
ORDER = {"origin", "client_order_id", "order_id", "symbol", "side", "qty", "status", "submitted_at",
         "filled_qty", "filled_avg_price", "filled_at"}
FILL = {"fill_id", "order_id", "filled_at", "qty", "price"}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def fields(row: Any, expected: set[str]) -> None:
    require(isinstance(row, dict) and row.keys() == expected, "unexpected or missing trace fields")


def token(value: Any, pattern: str) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def timestamp(value: Any) -> datetime:
    require(token(value, r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"), "expected UTC timestamp without fractions")
    return datetime.fromisoformat(value)


def number(value: Any, *, zero: bool = False) -> Decimal:
    require(token(value, r"(0|[1-9][0-9]{0,8})(\.[0-9]{0,7}[1-9])?"), "expected canonical decimal string")
    result = Decimal(value)
    require(result > 0 or zero, "expected positive quantity or price")
    return result


def text(value: Decimal) -> str:
    whole, point, fraction = format(value, "f").partition(".")
    return whole + (point + fraction.rstrip("0") if fraction.rstrip("0") else "")


def intent_for(decision: dict[str, Any], *, previous_feedback_sha256: str | None = None) -> dict[str, Any] | None:
    """Return one restart-stable synthetic intent or no intent for a hold decision."""
    fields(decision, DECISION)
    require(decision["source"] == "synthetic", "only synthetic decisions are accepted")
    for key in ("strategy_sha256", "data_sha256"):
        require(token(decision[key], r"[a-f0-9]{64}"), "expected strategy and data digests")
    require(previous_feedback_sha256 is None or token(previous_feedback_sha256, r"[a-f0-9]{64}"),
            "expected previous feedback digest")
    require(decision["previous_feedback_sha256"] == previous_feedback_sha256,
            "decision does not consume the supplied previous feedback")
    require(timestamp(decision["data_as_of"]) <= timestamp(decision["decided_at"]), "decision uses future data")
    require(token(decision["symbol"], r"[A-Z][A-Z0-9.-]{0,11}"), "invalid trace symbol")
    if decision["signal"] == "hold":
        require(decision["qty"] == "0", "hold must not request quantity")
        return None
    require(decision["signal"] in ("buy", "sell"), "invalid trace signal")
    number(decision["qty"])
    digest = content_hash(decision)
    return {"client_order_id": f"rsi198-{digest[:40]}", "decision_sha256": digest,
            "symbol": decision["symbol"], "side": decision["signal"], "qty": decision["qty"]}


def project_trace(
    decision: dict[str, Any], order: dict[str, Any] | None, fills: list[dict[str, Any]],
    *, previous_feedback_sha256: str | None = None,
) -> dict[str, Any]:
    """Reconcile a synthetic receipt bundle. Invalid linkage raises; nothing is persisted."""
    intent = intent_for(decision, previous_feedback_sha256=previous_feedback_sha256)
    require(isinstance(fills, list) and len(fills) <= 100, "expected a bounded fill list")
    trace = {"source": "synthetic", "broker_verified": False, "decision_sha256": content_hash(decision),
             "intent": intent, "order_id": None, "fill_ids": [], "feedback": None, "feedback_sha256": None}
    if order is None:
        require(not fills, "fills require an order")
        return trace | {"status": "no_signal" if intent is None else "awaiting_order"}
    require(intent is not None, "no order can be attributed to a hold decision")
    fields(order, ORDER)
    require(order["origin"] == "synthetic_bot", "manual and broker orders are not synthetic bot evidence")
    require(all(order[key] == intent[key] for key in ("client_order_id", "symbol", "side", "qty")),
            "order does not match the decision intent")
    require(token(order["order_id"], r"sim-order-[0-9]{1,12}"), "expected a synthetic order ID")
    submitted = timestamp(order["submitted_at"])
    require(timestamp(decision["decided_at"]) <= submitted, "order precedes decision")
    require(order["status"] in ("pending", "partially_filled", "filled", "cancelled", "rejected"), "invalid order status")
    trace["order_id"] = order["order_id"]

    unique: dict[str, dict[str, Any]] = {}
    with localcontext(prec=40):
        qty = gross = Decimal(0)
        last_fill = None
        for fill in fills:
            fields(fill, FILL)
            fill_id = fill["fill_id"]
            require(token(fill_id, r"sim-fill-[0-9]{1,12}") and fill["order_id"] == order["order_id"],
                    "fill does not match the synthetic order")
            if fill_id in unique:
                require(fill == unique[fill_id], "conflicting duplicate fill")
                continue
            fill_time = timestamp(fill["filled_at"])
            require(submitted <= fill_time, "fill precedes order")
            last_fill = max(last_fill, fill_time) if last_fill else fill_time
            amount = number(fill["qty"])
            qty += amount
            gross += amount * number(fill["price"])
            unique[fill_id] = fill
        expected_qty = number(order["qty"])
        require(qty == number(order["filled_qty"], zero=True) <= expected_qty, "filled quantity does not reconcile")
        if qty:
            require(timestamp(order["filled_at"]) == last_fill and gross == qty * number(order["filled_avg_price"]),
                    "filled price or time does not reconcile")
        else:
            require(order["filled_avg_price"] is None and order["filled_at"] is None, "unexpected fill price or time")

        trace["fill_ids"] = sorted(unique)
        status = order["status"]
        if status != "filled":
            require(qty < expected_qty and not (status in ("pending", "rejected") and qty)
                    and not (status == "partially_filled" and not qty), "order status disagrees with fill quantity")
            return trace | {"status": status}
        require(qty == expected_qty, "complete order must be fully filled")
        feedback = {"source": "synthetic", "decision_sha256": intent["decision_sha256"],
                    "client_order_id": intent["client_order_id"], "order_id": order["order_id"],
                    "receipt_sha256": content_hash({"order": order, "fills": [unique[k] for k in sorted(unique)]}),
                    "symbol": order["symbol"], "side": order["side"], "qty": text(qty),
                    "avg_price": order["filled_avg_price"], "filled_at": order["filled_at"],
                    "signed_share_delta": text(qty if order["side"] == "buy" else -qty),
                    "gross_notional_usd": text(gross)}
    return trace | {"status": "synthetic_filled", "feedback": feedback, "feedback_sha256": content_hash(feedback)}


def _unique_json(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON fields")
    return obj


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path, help="Trusted synthetic decision/order/fills JSON")
    parser.add_argument("--previous-feedback-sha256")
    args = parser.parse_args()
    try:
        with args.receipt.open("rb") as stream:
            raw = stream.read(256 * 1024 + 1)
        require(len(raw) <= 256 * 1024, "trace input too large")
        bundle = json.loads(raw, object_pairs_hook=_unique_json)
        fields(bundle, {"decision", "order", "fills"})
        result = project_trace(**bundle, previous_feedback_sha256=args.previous_feedback_sha256)
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(f"trace rejected: {exc}")
    print(canonical_json_bytes(result).decode("utf-8"), end="")


if __name__ == "__main__":
    main()
