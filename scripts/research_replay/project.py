"""Fail-closed projection of one frozen, synthetic-only shadow trial."""
from contextlib import closing
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import sqlite3

import core.price_volume_agents as m1
import core.price_volume_shadow as shadow
from core.price_volume_diagnostics import diagnostic_delta, project_receipt
from core.price_volume_research import (
    BASE_COST_SCENARIO, INITIAL_EQUITY_USD, STRESS_COST_SCENARIO, _metrics_for_result, evaluate_policy,
    research_utility,
)

SOURCE_REVISION = "1c2d51e9e31dfa25654bcba2f4b09390b65c69ad"
SOURCE_TREE = "86ec98986189967a5ff9ea4d1c6ec1079915098e"
SOURCE_HASHES_SHA256 = "18f0d7a32380ea699b3dfff7af1b2b121817e1d82316b3c595fc90c8230247a9"
SNAPSHOT_CLOCK = "2020-11-10T23:30:00+00:00"
ARM_NAMES = {"incumbent": "P0 incumbent", "candidate": "Candidate", "search": "Seeded control"}
MAX_DATABASE_BYTES = 10 * 1024 * 1024
MAX_EVENT_ROWS = 4096
SCENARIOS = ("base", "stress")
KEYS = [f"{arm}:{scenario}" for arm in ARM_NAMES for scenario in SCENARIOS]


class Mismatch(ValueError):
    pass


def require(condition, explanation):
    if not condition:
        raise Mismatch(explanation)


def cent(value):
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def unique_json_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "Duplicate JSON field in frozen event.")
    return obj


def reject_json_constant(_value):
    raise Mismatch("Nonfinite JSON value in frozen event.")


def frozen_digest(database):
    with database.open("rb") as stream:
        raw = stream.read(MAX_DATABASE_BYTES + 1)
    require(len(raw) <= MAX_DATABASE_BYTES, "Source exceeds the prototype size limit.")
    return sha256(raw).hexdigest()


def require_no_sidecars(database):
    require(not any(Path(f"{database}{s}").exists() for s in ("-wal", "-shm", "-journal")),
            "Source has SQLite sidecars; freeze it before display.")


class FrozenJournal:
    """Static snapshot only, not a reader for an active campaign or its WAL."""

    def __init__(self, database: Path):
        database = database.resolve(strict=True)
        require(database.is_file(), "Source snapshot is not a file.")
        require_no_sidecars(database)
        require(database.stat().st_size <= MAX_DATABASE_BYTES, "Source exceeds the prototype size limit.")
        self.database_sha256 = frozen_digest(database)
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as con:
            con.execute("PRAGMA query_only=ON")
            con.execute("PRAGMA trusted_schema=OFF")
            require(con.execute("PRAGMA quick_check").fetchall() == [("ok",)], "SQLite integrity check failed.")
            require(con.execute("SELECT type FROM sqlite_schema WHERE name='events'").fetchall() == [("table",)],
                    "Expected the frozen event table.")
            rows = con.execute("SELECT sequence, event_type, payload_json FROM events ORDER BY sequence LIMIT ?",
                               (MAX_EVENT_ROWS + 1,)).fetchall()
        require(len(rows) <= MAX_EVENT_ROWS, "Source exceeds the prototype event limit.")
        require_no_sidecars(database)
        require(frozen_digest(database) == self.database_sha256, "Frozen source bytes changed while being read.")
        require(all(type(seq) is int and type(event) is str and type(raw) is str for seq, event, raw in rows),
                "Frozen event rows must contain integer sequence and text fields.")
        require([row[0] for row in rows] == list(range(1, len(rows) + 1)), "Journal event sequence has a gap.")
        self.rows = []
        for seq, event, raw in rows:
            obj = json.loads(raw, object_pairs_hook=unique_json_object, parse_constant=reject_json_constant)
            require(type(obj) is dict, "Frozen event payload must be a JSON object.")
            self.rows.append({"sequence": seq, "event_type": event, "payload": obj})

    def read(self, kind):
        return [r for r in self.rows if r["event_type"] == kind]

def verify_trial_identity(trial):
    """Reconstruct the complete manual preregistration without an output path or journal."""
    require(type(trial["context"]) is dict and type(trial["proposal"]) is dict
            and type(trial["sessions"]) is list and type(trial["warmup"]) is list,
            "Manual trial context, proposal and input collections have invalid types.")
    prepared_at = shadow._utc(trial["prepared_at"])
    registered_at = shadow._utc(trial["registered_at"])
    require(prepared_at == registered_at, "Manual preparation and registration times must match.")
    prepared = shadow._prepare_identity(
        {"sessions": trial["sessions"], "search_seed": trial["search_seed"],
         "alternative_entry": trial["context"].get("experiment_contract") == m1.ENTRY_PROPOSAL_CONTRACT},
        {"source": "fixture", "captured_at": trial["captured_at"], "observations": trial["warmup"]},
        None, prepared_at,
    )
    registration = shadow._registration(prepared, trial["proposal"], registered_at)
    require(m1.canonical_json_bytes(trial) == m1.canonical_json_bytes(prepared | registration),
            "Trial identity does not match canonical manual preparation and registration.")


def observations(rows, sessions, symbols, *, gaps=False):
    captured = []
    by_day = {s["date"]: s for s in sessions}
    for event in rows:
        record = event["payload"]
        session = by_day[record["date"]]
        receipt_time = shadow._utc(record["recorded_at"])
        lag = (receipt_time - shadow._utc(session["close"])).total_seconds()
        keys = {"date", "recorded_at", "seconds_after_close", "missing_symbols" if gaps else "bars"}
        require(record.keys() == keys and record["recorded_at"] == receipt_time.isoformat()
                and m1.canonical_json_bytes(record["seconds_after_close"]) == m1.canonical_json_bytes(lag),
                "Capture event does not match the canonical recorded schema.")
        require(0 <= lag == record["seconds_after_close"] and receipt_time <= shadow._utc(SNAPSHOT_CLOCK),
                "Capture timestamp does not match the frozen session.")
        if gaps:
            missed = record["missing_symbols"]
            require(type(missed) is list and bool(missed) and all(type(symbol) is str for symbol in missed)
                    and sorted(set(missed)) == missed and set(missed) <= set(symbols),
                    "Recorded gap does not match the frozen cohort.")
        else:
            bars = record["bars"]
            require(m1.canonical_json_bytes(shadow._normalize_bars(bars)) == m1.canonical_json_bytes(bars)
                    and [bar["ticker"] for bar in bars] == symbols,
                    "Captured bars do not match the frozen cohort.")
        captured.append(record)
    return captured


def verify_receipt_metrics(receipt, event_id):
    """Check summary arithmetic in each saved result without rerunning the evaluator."""
    daily, final, metrics = receipt["daily_equity"], receipt["last_valuation"], receipt["metrics"]
    for mark in daily:
        equity, invested, exposure = (mark[key] for key in ("equity", "invested_value", "exposure"))
        require(all(type(value) in (int, float) and isfinite(value) for value in (equity, invested, exposure))
                and equity > 0 and invested >= 0 and exposure == invested / equity,
                f"Invalid daily valuation for {event_id}.")
    require(daily[-1]["date"] == final["date"] == receipt["last_valuation_date"]
            and daily[-1]["equity"] == final["equity"] and final["positions"] == receipt["open_positions"],
            f"Closing valuation does not match daily evidence for {event_id}.")
    friction = {"spread_usd": 0.0, "market_impact_usd": 0.0, "commission_usd": 0.0}
    turnover = 0.0
    for fill in receipt["fills"]:
        turnover += fill["gross_value"]
        for key in friction:
            friction[key] += fill[key if key == "commission_usd" else key.replace("_usd", "_cost_usd")]
    derived = _metrics_for_result(
        initial_equity=INITIAL_EQUITY_USD, final_equity=float(daily[-1]["equity"]),
        elapsed_days=(date.fromisoformat(receipt["end"]) - date.fromisoformat(receipt["start"])).days,
        daily_equity=daily, closed_trades=metrics["closed_trades"], open_positions=receipt["open_positions"],
        friction_costs=friction, turnover=turnover,
    )
    for field, expected in derived.items():
        require(m1.canonical_json_bytes(metrics[field]) == m1.canonical_json_bytes(expected),
                f"Saved accounting metric mismatch for {event_id}: {field}.")


def policy_comparison(receipts, diagnostics, dates):
    rows = []
    for event_id in KEYS:
        arm, scenario = event_id.split(":")
        event = receipts[event_id]
        receipt = event["result"]
        packet = diagnostics[arm][scenario]
        require(receipt["status"] == "complete" and packet["coverage"]["complete"]
                and [r["date"] for r in receipt["daily_equity"]] == dates,
                "At least one receipt is incomplete or does not match the session window.")
        verify_receipt_metrics(receipt, event_id)
        metrics = receipt["metrics"]
        reference = receipts[f"incumbent:{scenario}"]["result"]["metrics"]
        rows.append({
            "arm": arm, "scenario": scenario, "receipt_id": event_id,
            "receipt_sha256": event["result_sha256"],
            "policy_sha256": event["policy_hash"],
            "policy": receipt["policy"],
            **{key: metrics[key] for key in ("total_return", "max_drawdown", "closed_trade_count", "final_equity")},
            "drawdown_delta": metrics["max_drawdown"] - reference["max_drawdown"],
        })
    return rows


def verify_receipt_envelopes(receipts, trial, forward):
    # Bind each event envelope to the same identity as _policy_receipts,
    # without calling its cache or write path.
    scope = m1.content_hash({"trial": m1.content_hash(trial),
                             "forward_observations": m1.content_hash(forward)})
    start, end = forward[0]["date"], forward[-1]["date"]
    for arm in ARM_NAMES:
        policy_hash = m1.policy_hash(shadow.PolicySpec(**trial[arm]))
        for scenario in SCENARIOS:
            event_id = f"{arm}:{scenario}"
            event = receipts[event_id]
            expected = {
                "result_sha256": m1.content_hash(event["result"]),
                "policy_hash": policy_hash,
                "scope_sha256": scope,
                "evaluation_key": f"{scope}:{start}:{end}:{policy_hash}:{scenario}",
            }
            require(event.keys() == expected.keys() | {"event_id", "result"},
                    f"Unexpected saved receipt envelope for {event_id}.")
            for field, expected_value in expected.items():
                require(event.get(field) == expected_value,
                        f"Saved receipt envelope mismatch for {event_id}: {field}.")


def verify_receipt_replay(receipts, trial, forward, diagnostics):
    """Validate all six full results through the pinned, pure synthetic evaluator."""
    data = shadow._evaluation_data(trial, forward)
    require(diagnostics.keys() == ARM_NAMES.keys(), "Unexpected diagnostics arms.")
    for arm in ARM_NAMES:
        policy = shadow.PolicySpec(**trial[arm])
        require(type(diagnostics[arm]) is dict and diagnostics[arm].keys() == set(SCENARIOS),
                "Unexpected diagnostics scenarios.")
        for scenario in (BASE_COST_SCENARIO, STRESS_COST_SCENARIO):
            scenario_id = scenario.scenario_id
            event_id = f"{arm}:{scenario_id}"
            expected = evaluate_policy(data, policy, start=forward[0]["date"], end=forward[-1]["date"],
                                       friction_scenario=scenario)
            require(m1.canonical_json_bytes(receipts[event_id]["result"]) == m1.canonical_json_bytes(expected),
                    f"Saved evaluator result does not reproduce for {event_id}.")
            packet = project_receipt(expected, receipt_id=event_id, data=data)
            require(m1.canonical_json_bytes(diagnostics[arm][scenario_id]) == m1.canonical_json_bytes(packet),
                    f"Saved diagnostics do not reproduce for {event_id}.")


def verify_feedback_derivation(receipts, trial, forward, diagnostics, feedback):
    """Re-derive exported feedback from the verified inputs; never resimulate or write."""
    results = {arm: {scenario: receipts[f"{arm}:{scenario}"]["result"] for scenario in SCENARIOS}
               for arm in ARM_NAMES}
    comparisons = ("candidate", "search")
    scores = {arm: research_utility(results["incumbent"], results[arm]) for arm in comparisons}
    measured = [packet for arm in ("incumbent", "candidate") for packet in diagnostics[arm].values()]
    if not scores["candidate"]["comparable"]:
        reason = "incomplete_candidate_comparison"
    elif any(packet["coverage"]["warnings"].get("post_entry_discontinuities") for packet in measured):
        reason = "price_discontinuity_requires_review"
    elif any(packet["summary"]["closed_trades"] < trial["minimum_closed_trades"] for packet in measured):
        reason = "insufficient_closed_trades"
    else:
        reason = None
    verdict = ({"verdict": "inconclusive", "reason": reason, "signed_effects": {}} if reason else
               m1._hypothesis_outcome({"response": trial["proposal"]}, scores["candidate"]))
    spy = [bar["close"] for row in trial["warmup"] + forward for bar in row["bars"] if bar["ticker"] == "SPY"]
    prior = len(trial["warmup"]) - 1
    derived = {
        "trial_sha256": m1.content_hash(trial),
        "observation_sha256": m1.content_hash(forward),
        "window": [forward[0]["date"], forward[-1]["date"]],
        "candidate": trial["candidate"],
        "candidate_sha256": m1.policy_hash(shadow.PolicySpec(**trial["candidate"])),
        "receipts": {arm: {scenario: m1.content_hash(results[arm][scenario]) for scenario in SCENARIOS}
                     for arm in ARM_NAMES},
        "prediction": trial["proposal"]["prediction"],
        "hypothesis_outcome": verdict,
        "scores": scores,
        "comparison": {arm: {scenario: diagnostic_delta(diagnostics[arm][scenario],
                                                        diagnostics["incumbent"][scenario])
                             for scenario in SCENARIOS} for arm in comparisons},
        "market_context": {
            "spy_return_prior_equal_length_window": spy[prior] / spy[prior - len(forward)] - 1,
            "spy_return_forward_window": spy[-1] / spy[prior] - 1,
        },
    }
    derived["evidence_id"] = f"shadow:{m1.content_hash(derived)}"
    require(feedback.keys() == derived.keys(), "Unexpected settled feedback fields.")
    for field, value in derived.items():
        require(m1.canonical_json_bytes(feedback[field]) == m1.canonical_json_bytes(value),
                f"Saved feedback does not match verified evidence: {field}.")


def p0_account(receipt, verified_sha, packet, sessions):
    final = receipt["last_valuation"]
    metrics = receipt["metrics"]
    marks = final["positions"]
    require(marks == receipt["open_positions"] == metrics["open_positions"], "Position copies disagree.")
    daily = receipt["daily_equity"]
    invested = sum(Decimal(str(r["market_value"])) for r in marks)
    cash, equity = Decimal(str(final["cash"])), Decimal(str(final["equity"]))
    start = Decimal(str(metrics["initial_equity"]))
    realized = Decimal(str(metrics["realized_pnl"]))
    unrealized = Decimal(str(metrics["unrealized_pnl"]))
    require(cent(cash + invested) == cent(equity) == cent(start + realized + unrealized),
            "The P0/base equity identities do not balance to the cent.")
    require(cent(invested) == cent(daily[-1]["invested_value"])
            and cent(equity) == cent(daily[-1]["equity"]) == cent(metrics["final_equity"])
            and daily[-1]["date"] == final["date"] == receipt["last_valuation_date"],
            "The P0/base closing valuation does not match its daily marks.")
    for mark in marks:
        declared = Decimal(str(mark["market_value"]))
        quantity, price = Decimal(str(mark["quantity"])), Decimal(str(mark["last_mark"]))
        require(cent(quantity * price) == cent(declared)
                and cent(declared - Decimal(str(mark["entry_cash_cost"]))) == cent(mark["unrealized_pnl"]),
                "A P0/base open position does not reconcile to the cent.")
    trades = metrics["closed_trades"]
    require(len(trades) == metrics["closed_trade_count"], "P0/base closed trade count does not reconcile.")
    days = {r["date"] for r in sessions}
    fills = []
    ids = set()
    expected_costs = {"spread_usd": "spread_cost_usd", "market_impact_usd": "market_impact_cost_usd",
                      "commission_usd": "commission_usd"}
    for fill in receipt["fills"]:
        unique_id = f'{fill["date"]}:{fill["ticker"]}:{fill["side"]}'
        require(unique_id not in ids and fill["date"] in days and fill["side"] in ("BUY", "SELL")
                and fill["quantity"] > 0, "A P0/base fill is invalid or repeated.")
        ids.add(unique_id)
        reason = None
        if fill["side"] == "SELL":
            matching = [x for x in trades if x["ticker"] == fill["ticker"] and x["exit_date"] == fill["date"]]
            require(len(matching) == 1, "A simulated exit is missing its trade evidence.")
            reason = matching[0]["exit_reason"]
        fields = ("date", "ticker", "side", "quantity", "reference_price", "execution_price",
                  "gross_value", "cash_delta", *expected_costs.values())
        fills.append({"fill_id": f"{verified_sha}:{unique_id}", **{key: fill[key] for key in fields},
                      "exit_reason": reason})
    for label, data_key in expected_costs.items():
        total = sum(Decimal(str(row[data_key])) for row in fills)
        require(cent(total) == cent(metrics["friction_costs"][label]), "P0/base cost totals do not reconcile.")
    require(cent(start + sum(cent(row["cash_delta"]) for row in fills)) == cent(cash),
            "P0/base cash does not match the fill ledger.")
    require(cent(sum(Decimal(str(r["pnl"])) for r in trades)) == cent(realized)
            and cent(sum(Decimal(str(r["unrealized_pnl"])) for r in marks)) == cent(unrealized),
            "P0/base P&L does not match trades and open positions.")
    return {
        "last_valuation": final,
        "invested_value": float(invested),
        "initial_equity": metrics["initial_equity"],
        "realized_pnl": metrics["realized_pnl"],
        "unrealized_pnl": metrics["unrealized_pnl"],
        "max_drawdown": metrics["max_drawdown"],
        "closed_trade_count": metrics["closed_trade_count"],
        "friction_costs": metrics["friction_costs"],
        "daily_equity": [{key: row[key] for key in ("date", "equity", "invested_value", "exposure")} for row in daily],
        "fills": fills,
        "signal_features": packet["details"]["signal_features"],
        "receipt_id": "incumbent:base",
        "receipt_sha256": verified_sha,
    }


def snapshot(database: Path):
    view = {"status": "mismatch", "snapshot_clock": SNAPSHOT_CLOCK, "source_revision": SOURCE_REVISION,
            "source_tree": SOURCE_TREE, "account": None, "comparison": [], "feedback": None,
            "coverage": None, "journal_events": None, "database_sha256": None}
    try:
        journal = FrozenJournal(database)
        view.update(journal_events=len(journal.rows), database_sha256=journal.database_sha256)
        phases = {"campaign_started": 0, "shadow_observation": 1, "shadow_gap": 1,
                  "policy_evaluated": 2, "shadow_feedback": 3}
        initial = journal.read("campaign_started")
        require(len(initial) == 1 and initial[0]["sequence"] == 1
                and all(r["event_type"] in phases for r in journal.rows),
                "Expected one manual synthetic trial; unexpected or dispatched events are not allowed.")
        order = [phases[row["event_type"]] for row in journal.rows]
        require(order == sorted(order), "Capture and settlement event phases are out of order.")
        root = initial[0]["payload"]
        require(root.keys() == {"schema_version", "identity"} and type(root["schema_version"]) is int
                and root["schema_version"] == 1 and type(root["identity"]) is dict,
                "Unexpected manual registration schema.")
        trial = root["identity"]
        require(trial["kind"] == "price_volume_shadow"
                and trial["version"] == shadow.SHADOW_VERSION and trial["source"] == "fixture"
                and trial["source_hashes"] == shadow._source_hashes()
                and m1.content_hash(trial["source_hashes"]) == SOURCE_HASHES_SHA256
                and trial["prior_feedback"] is None,
                "Journal source, evaluator version, or synthetic lineage does not match.")
        verify_trial_identity(trial)
        prediction = trial["proposal"]["prediction"]
        require((prediction["metric"], prediction["direction"]) == ("max_drawdown", "decrease"),
                "This replay only shows a preregistered maximum-drawdown decrease hypothesis.")
        sessions = shadow._calendar(trial["sessions"])
        dates = [r["date"] for r in sessions]
        by_day = {r["date"]: r for r in sessions}
        require(sessions == trial["sessions"], "Registered window is not canonical.")
        earliest = 0
        last_intake = shadow._utc(trial["registered_at"])
        for row in journal.rows:
            if row["event_type"] not in ("shadow_observation", "shadow_gap"):
                continue
            require(earliest < len(dates) and row["payload"]["date"] == dates[earliest],
                    "Capture or gap is not for the earliest missing session.")
            intake = shadow._utc(row["payload"]["recorded_at"])
            require(intake >= last_intake, "Capture and gap intake timestamps must be nondecreasing.")
            last_intake = intake
            if row["event_type"] == "shadow_observation":
                earliest += 1
        forward = observations(journal.read("shadow_observation"), sessions, trial["symbols"])
        gaps = observations(journal.read("shadow_gap"), sessions, trial["symbols"], gaps=True)
        unresolved = sorted({r["date"] for r in gaps if r["date"] not in dates[:len(forward)]})
        latest = forward[-1] if forward else None
        coverage = {
            "expected": len(dates), "captured": len(forward), "window": [dates[0], dates[-1]],
            "latest_date": latest["date"] if latest else None,
            "latest_close": by_day[latest["date"]]["close"] if latest else None,
            "last_recorded_at": latest["recorded_at"] if latest else None,
            "gap_reports": len(gaps), "unresolved": unresolved,
            "valuation_date": None,
        }
        view.update(coverage=coverage, trial_sha256=m1.content_hash(trial),
                    source=trial["source"], search_seed=trial["search_seed"], registered_at=trial["registered_at"])
        evaluated = journal.read("policy_evaluated")
        settled = journal.read("shadow_feedback")
        if not settled:
            require(not evaluated, "Receipts exist without one settled feedback event.")
            status = ("gapped" if unresolved else "incomplete") if len(forward) != len(dates) else "awaiting settlement"
            return view | {"status": status, "reason": "Settlement and all six receipts are required."}
        require(len(forward) == len(dates) and not unresolved and len(settled) == 1
                and settled[0]["sequence"] == len(journal.rows),
                "Settlement does not match capture coverage or feedback is duplicated.")
        keys = [event["payload"]["event_id"] for event in evaluated]
        require(keys == KEYS, "Expected the six receipts in pinned arm/scenario evaluation order.")
        payload = settled[0]["payload"]
        require(payload.keys() == {"feedback", "diagnostics"}
                and type(payload["feedback"]) is dict and type(payload["diagnostics"]) is dict,
                "Unexpected settlement schema.")
        feedback, diagnostics = payload["feedback"], payload["diagnostics"]
        receipts = {event["payload"]["event_id"]: event["payload"] for event in evaluated}
        # Never pass saved nested structures to the trusted evaluator/diagnostic
        # calculation. First compare complete results and packets against fresh
        # outputs. Only then are the verified structures safe to dereference.
        verify_receipt_replay(receipts, trial, forward, diagnostics)
        verify_receipt_envelopes(receipts, trial, forward)
        verify_feedback_derivation(receipts, trial, forward, diagnostics, feedback)
        comparison = policy_comparison(receipts, diagnostics, dates)
        p0 = receipts["incumbent:base"]
        account = p0_account(p0["result"], p0["result_sha256"],
                             diagnostics["incumbent"]["base"], sessions)
        coverage["valuation_date"] = account["last_valuation"]["date"]
        return view | {"status": "settled", "account": account, "comparison": comparison,
                       "feedback": feedback, "reason": "All six evaluator receipts match the sealed trial."}
    except Mismatch as exc:
        return view | {"reason": str(exc)}
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, OSError, RecursionError,
            sqlite3.Error, m1.CampaignError) as exc:
        return view | {"reason": f"Frozen source or receipt verification failed ({type(exc).__name__})."}
