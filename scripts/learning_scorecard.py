"""Read-only RSI learning scorecard: validates ledger bindings, not free-form text."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re

SCHEMA = "learning-scorecard/v0.1"
ARMS = ("p0", "candidate", "seeded")
SCENARIOS = ("base", "stress")
KEYS = tuple(f"{a}:{s}" for a in ARMS for s in SCENARIOS)
METRICS = {
    "cagr": "fraction", "max_drawdown": "fraction", "closed_trades": "count",
    "total_return": "fraction", "cost": "currency",
}
SCOPE = ("source", "source_commit", "strategy_profile", "grammar", "task", "draw", "window",
         "trial_sha256", "observation_sha256", "kind")
PREDECESSOR_PHASES = ("captured_at", "settled_at", "verified_six_at")
HASH = re.compile(r"[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
EPSILON = Decimal("0.000000000001")  # Same tolerance as M1 hypothesis outcome.

def result(status, reason, **more):
    return {"status": status, "reason": reason, **more}

def decimal(value):
    if type(value) not in (int, float, str, Decimal):
        raise ValueError("expected finite decimal")
    try:
        x = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("expected finite decimal") from exc
    if not x.is_finite():
        raise ValueError("expected finite decimal")
    return x

def stamp(value):
    if not isinstance(value, str):
        raise ValueError("expected ISO timestamp with offset")
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError("expected ISO timestamp with offset")
    try:
        return t.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError("timestamp is outside the UTC range") from exc

def ishash(value, regex=HASH):
    return isinstance(value, str) and bool(regex.fullmatch(value))

def text(value):
    return isinstance(value, str) and bool(value.strip())

def count(value):
    return type(value) is int and value >= 0

def ids(values):
    return (isinstance(values, list) and all(text(x) for x in values)
            and len(values) == len(set(values)))

def identity(card):
    ref, exposure, reg = card["identity"], card["exposure"], card["registration"]
    if card["schema"] != SCHEMA or ref["kind"] not in ("actual", "synthetic"):
        raise ValueError("schema or actual/synthetic identity mismatch")
    for field in ("source", "strategy_profile", "grammar", "task", "researcher", "draw"):
        if not text(ref[field]):
            raise ValueError(f"missing identity: {field}")
    if ref["repo"] != "LangkunLong/RSI-Bot" or ref["repo_id"] != 895336219 or not ishash(ref["source_commit"], SHA):
        raise ValueError("repository identity mismatch")
    for field in ("request_sha256", "context_sha256", "trial_sha256", "response_sha256"):
        if not ishash(ref[field]):
            raise ValueError(f"missing or invalid {field}")
    if ref["observation_sha256"] is not None and not ishash(ref["observation_sha256"]):
        raise ValueError("invalid observation hash")
    if ref["observation_sha256"] == ref["trial_sha256"]:
        raise ValueError("trial and forward observation hashes must be distinct")
    if exposure["arm"] not in ("shown", "masked") or not all(ids(exposure[f]) for f in
            ("available_ids", "shown_ids", "cited_ids", "surface_cues")):
        raise ValueError("invalid exposure records")
    for field in ("model_route", "parser", "neutral_renderer"):
        if not text(card["design"][field]):
            raise ValueError(f"missing matched design field: {field}")
    for field in ("predecessor_request_sha256", "predecessor_context_sha256"):
        if not ishash(reg[field]):
            raise ValueError(f"invalid {field}")
    phases = card["phases"]
    order = [stamp(phases[key]) for key in (*PREDECESSOR_PHASES, "follow_up_at") if phases[key] is not None]
    if any(before > after for before, after in zip(order[:-1], order[1:], strict=True)):
        raise ValueError("capture/settlement/verification/follow-up out of order")
    if not isinstance(ref["window"], list) or len(ref["window"]) != 2:
        raise ValueError("expected exact forward window bounds")
    start, finish = map(stamp, ref["window"])
    if start >= finish or stamp(reg["prediction_at"]) >= start:
        raise ValueError("window order or predecessor prediction leakage")
    if phases["captured_at"] is not None and stamp(phases["captured_at"]) < finish:
        raise ValueError("capture sealed before window closed")
    if phases["settled_at"] is not None and phases["captured_at"] is None:
        raise ValueError("settlement recorded without capture")
    if phases["verified_six_at"] is not None and phases["settled_at"] is None:
        raise ValueError("verification recorded without settlement")
    decision = card["decision"]
    if phases.get("next_window_starts_at") is not None:
        next_start = stamp(phases["next_window_starts_at"])
        if any(at is not None and stamp(at) >= next_start
               for at in (decision["decided_at"], phases["follow_up_at"])):
            raise ValueError("next decision and follow-up must precede the next-window cutoff")
    if decision["decided_at"] is not None and phases["follow_up_at"] is not None:
        at = stamp(decision["decided_at"])
        if at != stamp(phases["follow_up_at"]):
            raise ValueError("follow-up timestamp does not match decision")
        if phases["verified_six_at"] is not None and at <= stamp(phases["verified_six_at"]):
            raise ValueError("decision must follow claimed predecessor verified-six time")
    if exposure["prior_id"] is not None and not text(exposure["prior_id"]):
        raise ValueError("invalid predecessor evidence ID")
    if not set(exposure["shown_ids"]) <= set(exposure["available_ids"]):
        raise ValueError("shown evidence was unavailable")
    if not set(exposure["cited_ids"]) <= set(exposure["shown_ids"]):
        raise ValueError("cited evidence was not shown")
    if exposure["prior_id"] in exposure["shown_ids"] and phases["settled_at"] is None:
        raise ValueError("shown outcome predates settlement")
    if exposure["evidence_frozen_at"] is not None:
        frozen = stamp(exposure["evidence_frozen_at"])
        if ((phases["settled_at"] is not None and frozen < stamp(phases["settled_at"])) or
                (phases["verified_six_at"] is not None and frozen < stamp(phases["verified_six_at"])) or
                (decision["decided_at"] is not None and frozen >= stamp(decision["decided_at"]))):
            raise ValueError("prior exposure frozen outside the verified-evidence-to-decision interval")
    if exposure["surface_cues"] or (exposure["arm"] == "masked" and
            (exposure["prior_id"] in exposure["shown_ids"] or card["decision"]["claim"] is not None)):
        raise ValueError("masked evidence or other leakage cue")
    return result("pass", "identity, chronology and declared exposure consistent")

def same_edit(a, b):
    # JSON normalizes 1.50 and 1.5, but do not treat bool and numerics as equal.
    if not isinstance(a, dict) or not isinstance(b, dict) or set(a) != {"field", "from", "to"} or set(a) != set(b):
        return False
    return all(a[k] == b[k] and (type(a[k]) is bool) == (type(b[k]) is bool) for k in a)

def legal(card, action):
    grammar, policies, allowed = (card["design"][k] for k in ("grammar_values", "parent_settings", "allowed_parents"))
    if not isinstance(action, dict) or set(action) != {"kind", "parent_policy", "edit"}:
        return False
    parent, edit, kind = (action[k] for k in ("parent_policy", "edit", "kind"))
    if not ishash(parent) or parent not in allowed or not isinstance(policies.get(parent), dict):
        return False
    if kind == "retain":
        return parent == card["registration"]["policies"]["p0"] and edit is None
    if kind != "edit" or not same_edit(edit, edit):
        return False
    field, before, after = (edit[k] for k in ("field", "from", "to"))
    if not text(field) or field not in grammar or field not in policies[parent]:
        return False
    return (type(before) not in (bool, type(None)) and type(after) not in (bool, type(None))
            and before == policies[parent][field] and before in grammar[field] and after in grammar[field]
            and before != after)

def hypothesis(spec):
    unit = spec["unit"]
    metric, direction, threshold = spec["metric"], spec["direction"], decimal(spec["minimum"])
    if metric not in ("cagr", "max_drawdown", "closed_trades") or unit != METRICS[metric]:
        raise ValueError("metric or unit is not registered for an M1 hypothesis")
    if direction not in ("increase", "decrease") or not 0 < threshold <= (1000 if unit == "count" else 1):
        raise ValueError("invalid hypothesis direction or threshold")
    if unit == "count" and threshold != threshold.to_integral_value():
        raise ValueError("count threshold must be integral")
    return metric, direction, threshold

def measurement(card):
    reg, phases, rows = card["registration"], card["phases"], card["receipts"]
    metric, direction, threshold = hypothesis(reg["hypothesis"])
    arms = reg["policies"]
    if set(arms) != set(ARMS) or len(set(arms.values())) != len(ARMS) or not all(map(ishash, arms.values())):
        raise ValueError("exact three distinct policy hashes required")
    scenarios = reg["scenarios"]
    if (set(scenarios) != set(SCENARIOS) or not all(map(ishash, scenarios.values()))
            or len(set(scenarios.values())) != len(SCENARIOS)):
        raise ValueError("distinct base/stress scenario hashes required")
    predecessor = {"kind": "edit", "parent_policy": reg["comparison_parent"], "edit": reg["actual_edit"]}
    if (reg["comparison_parent"] != arms["p0"] or card["design"]["allowed_parents"] != [arms["p0"]]
            or not legal(card, predecessor) or type(reg["seeded_search_seed"]) is not int):
        raise ValueError("registered predecessor parent/edit outside fixed-P0 contract")
    if not count(reg["minimum_closed_trades"]) or reg["minimum_closed_trades"] < 1 or not text(reg["cost_unit"]):
        raise ValueError("invalid precommitted activity floor or missing cost unit")
    if reg["scope_status"] not in ("verified", "unknown", "mismatch") or not text(reg["scope_reason"]):
        raise ValueError("missing or invalid scope verification")
    if reg["scope_status"] == "mismatch":
        raise ValueError(f'explicit scope mismatch: {reg["scope_reason"]}')
    by_key = {}
    receipt_ids, receipt_hashes, source_events = set(), set(), set()
    expected = reg["receipt_links"]
    required_scope = {k: card["identity"][k] for k in SCOPE}
    if not isinstance(expected, dict) or set(expected) - set(KEYS):
        raise ValueError("unexpected receipt link")
    for row in rows:
        key = f'{row["arm"]}:{row["scenario"]}'
        if key not in KEYS or key in by_key:
            raise ValueError("unexpected or duplicate receipt slot")
        link = {k: row[k] for k in ("receipt_id", "source_event_id", "result_sha256")}
        if (not text(link["receipt_id"]) or link["receipt_id"] in receipt_ids
                or not text(link["source_event_id"])
                or not ishash(link["result_sha256"]) or link["result_sha256"] in receipt_hashes
                or link["source_event_id"] in source_events):
            raise ValueError(f"invalid or duplicate receipt identity: {key}")
        if (row["scope"] != required_scope or row["policy_sha256"] != arms[row["arm"]]
                or row["scenario_sha256"] != scenarios[row["scenario"]] or expected.get(key) != link):
            raise ValueError(f"receipt scope/policy/scenario/link mismatch: {key}")
        if row["verification"] not in ("verified", "pending", "mismatch"):
            raise ValueError("invalid receipt verification tag")
        if row["verification"] == "mismatch":
            raise ValueError(f"receipt byte verification mismatch: {key}")
        receipt_ids.add(link["receipt_id"])
        receipt_hashes.add(link["result_sha256"])
        source_events.add(link["source_event_id"])
        by_key[key] = row
    proof = reg["receipt_verification"]
    manifest_evidence = proof.get("evidence_id") if isinstance(proof, dict) else None
    exposed_evidence = card["exposure"]["prior_id"]
    if text(manifest_evidence) and exposed_evidence is not None and exposed_evidence != manifest_evidence:
        raise ValueError("exposed predecessor ID does not match independently verified receipt manifest")
    if (len(by_key) != len(KEYS) or any(x["verification"] != "verified" for x in by_key.values())
            or phases["verified_six_at"] is None or required_scope["observation_sha256"] is None
            or reg["scope_status"] != "verified"):
        return result("unscorable", "inconclusive: bound scope or verified-six receipts incomplete",
                      receipts_verified=sum(r["verification"] == "verified" for r in by_key.values()),
                      verdict="inconclusive", raw_deltas=None, financial_values=None)
    if (not isinstance(proof, dict) or not text(manifest_evidence) or not text(proof.get("manifest_ref"))
            or not ishash(proof.get("manifest_sha256")) or not text(proof.get("verifier_id"))
            or proof["verifier_id"] == card["identity"]["researcher"]):
        return result("unscorable", "inconclusive: independent receipt verification evidence not attached",
                      receipts_verified=6, verdict="inconclusive", raw_deltas=None, financial_values=None)
    values, differences = {}, {}
    for key, row in by_key.items():
        if row["coverage"] not in ("valid", "uncertain") or set(row["metrics"]) != set(METRICS):
            raise ValueError(f"invalid coverage or metrics in {key}")
        m = {}
        for k, x in row["metrics"].items():
            m[k] = None if x is None else decimal(x)
        if ((m["closed_trades"] is not None and
                (m["closed_trades"] < 0 or m["closed_trades"] != m["closed_trades"].to_integral_value()))
                or (m["cost"] is not None and m["cost"] < 0)):
            raise ValueError(f"impossible activity or cost in {key}")
        values[key] = m
    for left, right in (("candidate", "p0"), ("seeded", "p0"), ("candidate", "seeded")):
        differences[f"{left}_minus_{right}"] = {
            s: {m: None if values[f"{left}:{s}"][m] is None or values[f"{right}:{s}"][m] is None
                else values[f"{left}:{s}"][m] - values[f"{right}:{s}"][m] for m in METRICS}
            for s in SCENARIOS
        }
    raw = differences["candidate_minus_p0"]
    coverage_activity = {
        a: all(by_key[f"{a}:{s}"]["coverage"] == "valid"
               and values[f"{a}:{s}"]["closed_trades"] is not None
               and values[f"{a}:{s}"]["closed_trades"] >= reg["minimum_closed_trades"]
               for s in SCENARIOS) for a in ARMS
    }
    financial_eligibility = {
        a: coverage_activity[a] and all(values[f"{a}:{s}"][m] is not None
                                       for s in SCENARIOS for m in {"cagr", "max_drawdown", metric})
        for a in ARMS
    }
    quality = dict(
        receipts_verified=6, raw_deltas=differences, financial_values=values, cost_unit=reg["cost_unit"],
        hypothesis={"metric": metric, "direction": direction, "minimum": threshold, "unit": METRICS[metric]},
        coverage_activity_eligible=coverage_activity,
        financial_comparison_eligible=financial_eligibility,
    )
    if not all(financial_eligibility[a] for a in ("p0", "candidate")):
        return result("unscorable", "inconclusive: coverage, activity floor, CAGR/drawdown comparability or registered metric",
                      verdict="inconclusive", **quality)
    signed = {s: raw[s][metric] * (1 if direction == "increase" else -1) for s in SCENARIOS}
    predicted = all(delta >= threshold - EPSILON for delta in signed.values())
    verdict = "supported" if predicted else "rejected"
    return result("pass", "receipt arithmetic recomputed; status is not a strategy-quality grade",
                  verdict=verdict, signed_effects=signed, **quality)

def action_axes(card):
    decision = card["decision"]
    made, proposed, actual = (decision[k] for k in ("decided_at", "proposed", "actual"))
    if made is None or card["phases"]["follow_up_at"] is None or actual is None:
        return result("unscorable", "follow-up decision or execution receipt unavailable"), None
    next_start = card["phases"].get("next_window_starts_at")
    if next_start is None:
        return result("unscorable", "prospective next-window cutoff unavailable"), None
    if not text(decision["execution_ref"]):
        return result("unscorable", "execution or retention receipt unavailable"), None
    if not legal(card, proposed) or not legal(card, actual) or proposed != actual:
        return result("fail", "proposed versus actual parent/edit mismatch or illegal action"), None
    if actual["kind"] == "retain":
        if decision["prediction"] is not None:
            return result("fail", "retain P0 is not a new experiment or prediction"), None
        return result("pass", "retained P0; no simulated slot rerun credited"), actual
    if (actual["parent_policy"] == card["registration"]["comparison_parent"]
            and same_edit(actual["edit"], card["registration"]["actual_edit"])):
        return result("fail", "retested identical predecessor; not a new authorized shadow choice"), None
    prediction = decision["prediction"]
    if prediction is None:
        return result("unscorable", "next prediction not recorded"), None
    try:
        hypothesis(prediction)
    except (ValueError, KeyError, TypeError) as exc:
        return result("fail", f"invalid next hypothesis: {exc}"), None
    if (not same_edit(prediction["edit"], actual["edit"]) or prediction["parent_policy"] != actual["parent_policy"]
            or not text(prediction["rationale"])):
        return result("fail", "next prediction does not bind to the actual edit/parent"), None
    predicted_at, decided_at = stamp(prediction["at"]), stamp(made)
    if stamp(prediction["next_window_starts_at"]) != stamp(next_start):
        raise ValueError("next prediction does not match the next-window cutoff")
    if predicted_at > decided_at or predicted_at >= stamp(next_start):
        raise ValueError("next action or prediction not precommitted before outcome window")
    # Both arms commit after the common evidence is available to the custodian;
    # only the shown arm receives it. A claimed revision cannot predate its evidence.
    for cutoff in (card["phases"]["verified_six_at"], card["exposure"]["evidence_frozen_at"]):
        if cutoff is not None and predicted_at <= stamp(cutoff):
            raise ValueError("next prediction must follow predecessor verification and evidence freeze")
    return result("pass", "legal edit, actual execution and prospective prediction match"), actual

def slot_freshness(card, actual):
    repeated = card["decision"].get("is_repeat")
    if repeated is not None and type(repeated) is not bool:
        return result("fail", "scored decision repeat flag must be boolean or null")
    if actual["kind"] == "retain":
        if repeated is True:
            return result("fail", "retaining P0 is not an experimental repeat")
        return None
    used, repeats = (card["resource_use"][k] for k in ("used_slots", "repeats"))
    if used is None or repeats is None:
        return result("unscorable", "scored edit repeat accounting incomplete")
    if not count(used) or not count(repeats) or used == 0 or repeats > used:
        return result("fail", "scored edit has no used slot or inconsistent repeat counts")
    if repeats in (0, used):
        inferred = repeats == used
        if repeated is not None and repeated != inferred:
            return result("fail", "scored edit repeat flag contradicts aggregate counts")
        repeated = inferred
    if repeated is None:
        return result("unscorable", "mixed repeat counts do not identify the scored edit")
    if repeated:
        return result("fail", "scored edit was a repeat; no fresh decision or learning credit")
    return None

def structured_use(card, strategy, action):
    exposure, decision = card["exposure"], card["decision"]
    if exposure["arm"] == "masked":
        return result("not_applicable", "masked outcome unavailable; no citation credit or penalty")
    prior, claim = exposure["prior_id"], decision["claim"]
    if not prior or not exposure["evidence_frozen_at"] or prior not in exposure["shown_ids"] or strategy["status"] != "pass":
        return result("unscorable", "no verified, determinate and shown predecessor to credit")
    if action["status"] == "fail":
        return result("fail", "declared inference does not bind to a legal, eligible executed action")
    if action["status"] != "pass":
        return result("unscorable", "follow-up action not established")
    if not isinstance(claim, dict) or prior not in exposure["cited_ids"] or claim.get("evidence_id") != prior or not text(decision["evidence_statement"]):
        return result("fail", "verified shown evidence was not explicitly cited and interpreted")
    metric, h = card["registration"]["hypothesis"]["metric"], strategy["hypothesis"]
    required = {
        "metric": metric, "unit": h["unit"], "direction": h["direction"],
        "parent_policy": card["registration"]["comparison_parent"],
        "candidate_policy": card["registration"]["policies"]["candidate"],
        "verdict": strategy["verdict"],
    }
    if (any(claim.get(k) != v for k, v in required.items()) or not same_edit(claim.get("tested_edit"), card["registration"]["actual_edit"])
            or claim.get("decision") != decision["actual"]):
        return result("fail", "wrong metric/unit/verdict/policy attribution/edit/action")
    claimed = claim.get("raw_candidate_minus_parent", {})
    if (not isinstance(claimed, dict) or set(claimed) != set(SCENARIOS)
            or any(abs(decimal(claimed[s]) - strategy["raw_deltas"]["candidate_minus_p0"][s][metric]) > EPSILON
                   for s in SCENARIOS)):
        return result("fail", "wrong or missing signed raw delta in one or more scenarios")
    return result("pass", "structured evidence claim matches receipts and actual choice; prose not scored")

def evidence_use(card, structured):
    if structured["status"] != "pass":
        return result(structured["status"], structured["reason"])
    review, ref, exposure = card["semantic_review"], card["identity"], card["exposure"]
    if review is None:
        return result("unscorable", "independent blinded semantic adjudication required")
    if (not text(review["reviewer_id"]) or review["reviewer_id"] == ref["researcher"] or review["blinded"] is not True
            or any(review[k] != ref[k] for k in ("request_sha256", "trial_sha256", "response_sha256"))
            or review["evidence_id"] != exposure["prior_id"]
            or not all(text(review[k]) for k in ("cited_fact", "interpretation", "action_link", "reason"))
            or stamp(review["reviewed_at"]) < stamp(card["decision"]["decided_at"])
            or review["status"] not in ("pass", "fail", "unscorable")):
        return result("unscorable", "review missing independence, blinding, exact receipt binding or explicit reasons")
    return result(review["status"], review["reason"], attested=True)

def resources(card):
    design, use = card["design"], card["resource_use"]
    limits = design["budget"]
    size = limits["offered_slots"]
    if not count(size) or size < 1:
        raise ValueError("offer a positive precommitted slot count")
    used = {k: use[k] for k in ("used_slots", "repeats", "model_calls", "tokens", "executed_backtests", "cached_backtests")}
    if any(v is not None and not count(v) for v in used.values()):
        raise ValueError("negative or nonintegral resource count")
    cost = None if use["cost"] is None else decimal(use["cost"])
    used["cost"] = cost
    if cost is not None and cost < 0:
        raise ValueError("negative cost")
    cap_keys = ("model_calls", "tokens", "executed_backtests", "cost")
    if not all(decimal(limits[k]) >= 0 for k in cap_keys) or not all(count(limits[k]) for k in cap_keys[:-1]):
        raise ValueError("invalid resource ceilings")
    unknowns = [k for k, v in used.items() if v is None]
    offered = {"offered_slots": size, "recorded": used, "unknown": unknowns, "cost_unit": limits["cost_unit"]}
    if not text(limits["cost_unit"]) or use["cost_unit"] != limits["cost_unit"]:
        raise ValueError("missing or mismatched resource currency")
    if ((used["used_slots"] is not None and used["used_slots"] > size)
            or any(used[k] is not None and used[k] > decimal(limits[k]) for k in cap_keys)
            or (used["used_slots"] is not None and used["repeats"] is not None and used["repeats"] > used["used_slots"])):
        return result("fail", "budget exceeded or repeat accounting inconsistent", **offered)
    if unknowns:
        return result("unscorable", "unknown resources remain unknown", **offered)
    return result("pass", "resources recorded within matched ceilings", **offered)

def endpoint(card, actual):
    spec = card["design"]["endpoint"]
    if spec is None:
        return result("unscorable", "no independent predeclared next-choice target")
    if not text(spec["custodian_id"]) or spec["custodian_id"] == card["identity"]["researcher"]:
        return result("unscorable", "endpoint independence undocumented")
    if not text(spec["id"]) or not ishash(spec["source_sha256"]) or not spec["acceptable_choices"]:
        return result("unscorable", "missing endpoint definition or source")
    if stamp(spec["registered_at"]) > stamp(card["registration"]["prediction_at"]):
        raise ValueError("endpoint target specified after predecessor prediction")
    if not all(legal(card, choice) for choice in spec["acceptable_choices"]):
        raise ValueError("preregistered endpoint contains illegal choices")
    if actual is None:
        return result("unscorable", "actual next choice not independently established")
    hit = actual in spec["acceptable_choices"]
    return result("pass" if hit else "fail", "match to independent predeclared next-choice target",
                  endpoint_id=spec["id"], hit=hit)

def assess(card):
    """An internally valid sidecar may contain failed/unscorable individual axes."""
    sections = ("identity", "strategy_measurement", "action_prediction", "structured_evidence_use",
                "semantic_evidence_use", "next_choice", "resources")
    try:
        check = identity(card)
        strategy = measurement(card)
        try:
            action, actual = action_axes(card)
            if actual is not None:
                action = slot_freshness(card, actual) or action
        except (TypeError, KeyError, InvalidOperation) as exc:
            action, actual = result("fail", f"invalid structured action/prediction: {exc}"), None
        try:
            structured = structured_use(card, strategy, action)
        except (TypeError, ValueError, KeyError, InvalidOperation) as exc:
            structured = result("fail", f"invalid structured evidence claim: {exc}")
        try:
            semantic = evidence_use(card, structured)
        except (TypeError, ValueError, KeyError) as exc:
            semantic = result("unscorable", f"invalid review attestation: {exc}")
        try:
            tracked = resources(card)
        except (TypeError, ValueError, KeyError, InvalidOperation) as exc:
            tracked = result("fail", f"invalid resource ledger: {exc}")
        next_choice = endpoint(card, actual)
        if next_choice["status"] in ("pass", "fail") and (
                strategy["status"] != "pass" or tracked["status"] != "pass" or action["status"] != "pass"):
            next_choice = result("unscorable", "raw choice match retained but evidence, resources or action eligibility incomplete",
                                 observed_hit=next_choice["hit"], endpoint_id=next_choice["endpoint_id"])
        return dict(zip(sections, (check, strategy, action, structured, semantic, next_choice, tracked), strict=True))
    except (TypeError, ValueError, KeyError, InvalidOperation) as exc:
        return {"identity": result("fail", f"hard invalid ledger: {exc}")} | {
            k: result("unscorable", "hard invalid: excluded from comparison") for k in sections[1:]
        }

def pair(a, b):
    left, right = assess(a), assess(b)
    hits = {"shown": None, "masked": None}
    arms = [card.get("exposure", {}).get("arm") if isinstance(card, dict)
            and isinstance(card.get("exposure"), dict) else None for card in (a, b)]
    if arms[0] != arms[1]:
        for arm, panel in zip(arms, (left, right), strict=True):
            if arm in ("shown", "masked"):
                endpoint_panel = panel["next_choice"]
                hits[arm] = endpoint_panel.get("hit", endpoint_panel.get("observed_hit"))
    if left["identity"]["status"] != "pass" or right["identity"]["status"] != "pass":
        return result("fail", "hard invalid sidecar cannot enter matched comparison",
                      hits=hits, descriptive_difference=None)
    x, y = a["identity"], b["identity"]
    bound = set(SCOPE) | {"source_commit", "researcher", "repo_id"}
    exp_a, exp_b = a["exposure"], b["exposure"]
    regs = [{k: v for k, v in card["registration"].items() if k != "prediction_at"} for card in (a, b)]
    if (any(x[k] != y[k] for k in bound) or a["design"] != b["design"] or regs[0] != regs[1]
            or sorted(a["receipts"], key=lambda row: (row["arm"], row["scenario"])) !=
            sorted(b["receipts"], key=lambda row: (row["arm"], row["scenario"]))
            or exp_a["prior_id"] != exp_b["prior_id"]
            or set(exp_a["available_ids"]) != set(exp_b["available_ids"])
            or {exp_a["arm"], exp_b["arm"]} != {"shown", "masked"}
            or set(exp_a["shown_ids"]) ^ set(exp_b["shown_ids"]) != {exp_a["prior_id"]}
            or x["request_sha256"] == y["request_sha256"] or x["context_sha256"] == y["context_sha256"]):
        return result("fail", "unmatched arms, task/draw/window, design, prior evidence, or treatment identity",
                      hits=hits, descriptive_difference=None)
    chronology_a, chronology_b = (
        {"prediction_at": card["registration"]["prediction_at"],
         **{key: card["phases"][key] for key in PREDECESSOR_PHASES}}
        for card in (a, b)
    )
    for key, first in chronology_a.items():
        second = chronology_b[key]
        if first is not None and second is not None and stamp(first) != stamp(second):
            return result("fail", f"unmatched predecessor chronology: {key}", hits=hits, descriptive_difference=None)
    if None in chronology_a.values() or None in chronology_b.values():
        return result("unscorable", "matched contrast needs complete predecessor chronology",
                      hits=hits, descriptive_difference=None)
    frozen_a, frozen_b = (exp["evidence_frozen_at"] for exp in (exp_a, exp_b))
    if frozen_a is None or frozen_b is None:
        return result("unscorable", "matched contrast needs a validated evidence-freeze time in both arms",
                      hits=hits, descriptive_difference=None)
    if stamp(frozen_a) != stamp(frozen_b):
        return result("fail", "unmatched evidence-freeze time", hits=hits, descriptive_difference=None)
    start_a, start_b = (card["phases"].get("next_window_starts_at") for card in (a, b))
    if start_a is None or start_b is None:
        return result("unscorable", "matched contrast needs a next-window cutoff in both arms",
                      hits=hits, descriptive_difference=None)
    if stamp(start_a) != stamp(start_b):
        return result("fail", "unmatched next-window cutoff", hits=hits, descriptive_difference=None)
    if any(not isinstance(panel["next_choice"].get("hit"), bool) for panel in (left, right)):
        return result("unscorable", "matched but one or both next-choice endpoints incomplete",
                      hits=hits, descriptive_difference=None)
    return result("pass", "valid descriptive pair; one pair is not learning efficacy",
                  hits=hits, descriptive_difference=int(hits["shown"]) - int(hits["masked"]))

def load_card(path):
    def strict_object(rows):
        obj = {}
        for key, value in rows:
            if key in obj:
                raise ValueError(f"duplicate JSON key: {key}")
            obj[key] = value
        return obj
    def invalid_const(value):
        raise ValueError(f"invalid numeric constant: {value}")
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=strict_object, parse_constant=invalid_const)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sidecar")
    parser.add_argument("--control", help="optional independently transcribed shown/masked counterpart")
    args = parser.parse_args()
    try:
        a = load_card(args.sidecar)
        checked = assess(a)
        if args.control:
            checked["matched_pair"] = pair(a, load_card(args.control))
    except (OSError, ValueError) as exc:
        checked = {"identity": result("fail", str(exc))}
    print(json.dumps(checked, indent=2, default=str, sort_keys=True))
    return 2 if any(checked.get(k, {}).get("status") == "fail" for k in ("identity", "matched_pair")) else 0

if __name__ == "__main__":
    raise SystemExit(main())
