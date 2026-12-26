"""Opt-in offline chronological research controller using the native evaluator.

The reveal adapter is trusted custody code, separate from the supplied fixture
worker. The controller does not provision a paid route or execute orders.
"""

from __future__ import annotations

import json
import platform
import re
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import numpy as np
import pandas as pd

from core import price_volume_agents as m1
from core.price_volume_episodes import ResearcherArtifact
from core.price_volume_research import (
    BASE_COST_SCENARIO,
    INITIAL_EQUITY_USD,
    STRESS_COST_SCENARIO,
    PolicyActivation,
    PolicySpec,
    evaluate_policy_schedule,
    research_prefix_digest,
    research_utility,
)

P0 = PolicySpec()
SCENARIOS = (BASE_COST_SCENARIO, STRESS_COST_SCENARIO)
MAX_DECISIONS = 8
_FIXTURE_RUNTIME = {"model": "offline-fixture", "reasoning_effort": "none"}
_HASH = re.compile(r"[a-f0-9]{64}")
_PROVIDER_EVENTS = ("worker_started", "worker_settled", "worker_failed")


@dataclass(frozen=True)
class Window:
    """Exact exchange sessions and causal input digest ending at the last close."""

    sessions: tuple[str, ...]
    prefix_sha256: str


def _calendar(sessions: tuple[str, ...]) -> bool:
    return (
        type(sessions) is tuple and bool(sessions)
        and all(type(day) is str and date.fromisoformat(day).isoformat() == day for day in sessions)
        and tuple(sorted(set(sessions))) == sessions
    )


def _plan(warmup: tuple[str, ...], windows: tuple[Window, ...], researcher: ResearcherArtifact) -> dict[str, Any]:
    if type(windows) is not tuple or not 2 <= len(windows) <= MAX_DECISIONS + 1:
        raise ValueError("one bootstrap window and one to eight decisions are required")
    if not all(
        isinstance(w, Window) and _calendar(w.sessions)
        and isinstance(w.prefix_sha256, str) and _HASH.fullmatch(w.prefix_sha256)
        for w in windows
    ):
        raise ValueError("invalid window calendar or prefix identity")
    if not _calendar(warmup) or len(warmup) < 200 or not _calendar(
        warmup + tuple(day for w in windows for day in w.sessions)
    ):
        raise ValueError("a disjoint chronology and at least 200 warmup sessions are required")
    if windows[-1].sessions[-1] >= m1.PANEL_RANGES["audit"][0]:
        raise ValueError("offline development replay must end before the reserved audit period")
    core = Path(__file__).resolve().parents[1]
    sources = (
        "selection/continuous.py", "price_volume_agents.py", "price_volume_episodes.py",
        "price_volume_model.py", "price_volume_research.py", "backtest_fills.py",
    )
    return {
        "contract": m1.CONTINUOUS_CONTRACT,
        "mode": "offline_fixture",
        "source_hashes": {name: m1.file_hash(core / name) for name in sources},
        "runtime": {
            "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
            "numpy": np.__version__, "pandas": pd.__version__,
        },
        "warmup": list(warmup), "windows": [asdict(window) for window in windows],
        "researcher_sha256": researcher.sha256,
        "initial_policy": P0.settings(), "grammar": {k: list(v) for k, v in m1.STRATEGY_GRAMMAR.items()},
        "risk": "native-p0-activity-and-drawdown/v1",
        "cost_scenarios": [asdict(s) for s in SCENARIOS],
        "route": _FIXTURE_RUNTIME,
        "probes_per_decision": 2, "max_dispatches": 3 * (len(windows) - 1),
        "max_provider_cost_usd": "0",
    }


def plan_replay(
    warmup: tuple[str, ...], windows: tuple[Window, ...], researcher: ResearcherArtifact,
) -> dict[str, Any]:
    plan = _plan(warmup, windows, researcher)
    return {**plan, "plan_sha256": m1.content_hash(plan)}


class _Tape:
    """Verify old events in chronological order, appending only at the tail."""

    def __init__(self, journal: m1.CampaignJournal):
        self.journal = journal
        self.events = journal.read()
        self.index = 0
        if any(event["sequence"] != i for i, event in enumerate(self.events, 1)):
            raise m1.CampaignBlocked("continuous journal has a sequence gap")

    def next_kind(self) -> str | None:
        return self.events[self.index]["event_type"] if self.index < len(self.events) else None

    def consume(self, kind: str) -> dict[str, Any]:
        if self.next_kind() != kind:
            raise m1.CampaignBlocked(f"missing or misplaced continuous event: {kind}")
        event = self.events[self.index]
        self.index += 1
        return event["payload"]

    def record(self, kind: str, payload: dict[str, Any]) -> None:
        if self.next_kind() is None:
            self.journal.append(kind, payload)
        elif m1.content_hash(self.consume(kind)) != m1.content_hash(payload):
            raise m1.CampaignBlocked(f"continuous event does not replay: {kind}")

    def dispatch(
        self, call_id: str, request: dict[str, Any], agent: dict[str, Any],
        worker: Callable[..., dict[str, Any]], limit: int, scratch: Path,
    ) -> dict[str, Any]:
        identity = {"call_id": call_id, "request_sha256": m1.content_hash(request)}
        if self.next_kind() == "reserved":
            if self.consume("reserved") != identity:
                raise m1.CampaignBlocked("continuous dispatch reservation does not match")
            if self.next_kind() is not None:
                intent = {**identity, "request": request, "agent": agent, "agent_hash": m1.agent_hash(agent),
                          **_FIXTURE_RUNTIME, "budget_reservation": None}
                if self.consume("dispatch_intent") != intent:
                    raise m1.CampaignBlocked("continuous dispatch intent does not match")
                if self.next_kind() == "worker_started":
                    started = self.consume("worker_started")
                    if started.get("call_id") != call_id or type(started.get("pid")) is not int:
                        raise m1.CampaignBlocked("unexpected worker start identity")
                if self.next_kind() in _PROVIDER_EVENTS[1:]:
                    kind = self.next_kind()
                    actual = self.consume(kind)
                    if actual.get("call_id") != call_id or set(actual) != {"call_id", "result"}:
                        raise m1.CampaignBlocked("continuous worker settlement does not match")
                    if kind == "worker_failed":
                        raise m1.CampaignBlocked(f"continuous worker failed for {call_id}; no retry")
                elif self.next_kind() is not None:
                    raise m1.CampaignBlocked("unsettled dispatch precedes another event")
        elif self.next_kind() is not None:
            raise m1.CampaignBlocked("unexpected event before dispatch")
        if len(self.journal.find("reserved", "call_id", call_id)) > 1 or len(
            self.journal.find("dispatch_intent", "call_id", call_id)
        ) > 1 or sum(len(self.journal.find(kind, "call_id", call_id)) for kind in _PROVIDER_EVENTS[1:]) > 1:
            raise m1.CampaignBlocked("duplicate continuous dispatch receipt")

        def detached_worker(agent, request, **kwargs):
            # Own both sides of the callback boundary: a reused fixture object
            # must not change earlier evidence or commitments after settlement.
            envelope = json.loads(m1.canonical_json_bytes({"agent": agent, "request": request}))
            result = worker(envelope["agent"], envelope["request"], **kwargs)
            return json.loads(m1.canonical_json_bytes(result))

        # _dispatch_once reserves durably, reuses only matching metered settlements,
        # and refuses to re-dispatch an ambiguous intent after interruption.
        result = m1._dispatch_once(
            self.journal, call_id=call_id, request=request, agent=agent, worker=detached_worker,
            runtime={
                **_FIXTURE_RUNTIME, "worker_dir_factory": lambda: mkdtemp(dir=scratch),
                "cleanup_worker_dirs": True,
            },
            comparison_limit=limit,
        )
        # A durable, metered return is not necessarily a successful response.
        if result.get("status") != "complete":
            raise m1.CampaignBlocked(f"continuous worker failed for {call_id}; no retry")
        if result.get("provider_cost_usd") != "0":
            raise m1.CampaignBlocked("offline fixture requires known zero provider cost")
        self.record("continuous_worker_receipt", {"call_id": call_id, "result_sha256": m1.content_hash(result)})
        return result


def _prefix(
    data: dict[str, Any], sessions: tuple[str, ...], windows: tuple[Window, ...],
) -> None:
    cutoff = sessions[-1]
    if tuple(data.get("sessions", ())) != sessions or data.get("metadata", {}).get("data_cutoff") != cutoff:
        raise m1.CampaignBlocked("revealed chronology does not match its locked prefix")
    known = set(sessions)
    if (
        not set(data["bars"]["date"]).issubset(known)
        or (data["membership"]["effective_date"] > cutoff).any()
        or any((row.get(key) or "") > cutoff for row in data["identity_map"]
               for key in ("identity_asof", "admitted_start", "admitted_end"))
    ):
        raise m1.CampaignBlocked("future or unregistered rows in revealed input")
    if set(data["bars"].loc[data["bars"]["ticker"] == "SPY", "date"]) != known:
        raise m1.CampaignBlocked("missing SPY session in revealed prefix")
    for window in windows:
        if research_prefix_digest(data, window.sessions[-1]) != window.prefix_sha256:
            raise m1.CampaignBlocked("revealed input changed or does not match its frozen prefix")


def _evaluate(
    data: dict[str, Any], schedule: tuple[PolicyActivation, ...], start: str, end: str, boundary: bool,
) -> dict[str, Any]:
    return {
        scenario.scenario_id: evaluate_policy_schedule(
            data, schedule, start=start, end=end, boundary=boundary, opening_policy=P0, friction_scenario=scenario,
        )
        for scenario in SCENARIOS
    }


def _check_carry(previous: dict[str, Any], current: dict[str, Any], old_end: str, first_day: str) -> None:
    for name, prior in previous.items():
        result = current[name]
        for key in ("fills", "daily_equity", "skipped_entries"):
            if [row for row in result[key] if row["date"] <= old_end] != prior[key]:
                raise m1.CampaignBlocked(f"portfolio history changed at a boundary: {name}/{key}")
        prefix = prior["continuity"]["fill_intents"]
        new = result["continuity"]["fill_intents"]
        if new[:len(prefix)] != prefix:
            raise m1.CampaignBlocked("historical order lineage changed at a boundary")
        pending = {order["intent_id"]: order for orders in prior["pending_intents"].values() for order in orders}
        for fill, intent in zip(result["fills"][len(prefix):], new[len(prefix):], strict=True):
            if fill["date"] == first_day:
                expected = pending.get(intent["intent_id"])
                if expected is None or any(expected.get(key) != val for key, val in intent.items()):
                    raise m1.CampaignBlocked("first next-open fill did not preserve the committed prior order")


def _window_metrics(results: dict[str, Any], window: Window) -> dict[str, Any]:
    first, end = window.sessions[0], window.sessions[-1]
    reduced = {}
    for name, row in results.items():
        if row["status"] != "complete":
            reduced[name] = {"status": "incomplete", "metrics": None}
            continue
        earlier = [mark for mark in row["daily_equity"] if mark["date"] < first]
        opening = earlier[-1]["equity"] if earlier else INITIAL_EQUITY_USD
        start = earlier[-1]["date"] if earlier else first
        marks = [mark["equity"] for mark in row["daily_equity"] if mark["date"] >= first]
        elapsed = (date.fromisoformat(end) - date.fromisoformat(start)).days
        ratio = marks[-1] / opening
        high = opening
        drawdown = 0.0
        for equity in marks:
            high = max(high, equity)
            drawdown = max(drawdown, 1.0 - equity / high)
        reduced[name] = {
            "status": "complete",
            "metrics": {
                "cagr": ratio ** (365.25 / elapsed) - 1.0 if elapsed else None,
                "max_drawdown": drawdown, "total_return": ratio - 1.0,
                "initial_equity": opening, "final_equity": marks[-1],
                "closed_trade_count": sum(fill["side"] == "SELL" and fill["date"] >= first for fill in row["fills"]),
            },
        }
    return reduced


def _probe_metrics(data, schedule, window, start, end, boundary, policy):
    edited = (*schedule[:-1], PolicyActivation(window.sessions[0], policy))
    return _window_metrics(_evaluate(data, edited, start, end, boundary), window)


def _complete(results: dict[str, Any]) -> bool:
    return all(row["status"] == "complete" for row in results.values())


def _request(
    phase: str, turn: int, settled: dict[str, Any], history: list[dict[str, Any]],
    incumbent: PolicySpec, probes: list[dict[str, Any]], slot: int | None = None,
) -> dict[str, Any]:
    # No plan digest, future calendar, filenames, data/availability counts or
    # results from unrevealed windows ever enter the research worker request.
    cards = {
        m1.policy_hash(incumbent): incumbent.settings(),
        **{p["policy_hash"]: p["policy"] for p in probes if p["status"] == "measured"},
    }
    return m1._context({
        "phase": phase, "experiment_contract": m1.CONTINUOUS_CONTRACT, "turn": turn, "probe_slot": slot,
        "instruction": (
            "Propose one legal field change to a listed measured parent. Probe only settled history."
            if phase == "continuous_probe" else
            "Commit KEEP (incumbent), ADOPT (one eligible measured policy), or ABSTAIN (no new entries). "
            "KEEP reenables incumbent entries. Exits and committed next-open orders remain active. "
            "Cite shown evidence and make a falsifiable prediction against keeping the current action."
        ),
        "settled_account": settled,
        "prior_decisions": history[-2:],
        "probes": probes,
        "incumbent_policy_hash": m1.policy_hash(incumbent),
        "allowed_parent_policy_hashes": list(cards),
        "measured_policies": cards,
        "evidence_ids": [settled["evidence_id"], *(p["evidence_id"] for p in probes),
                         *(event["evidence_id"] for event in history[-2:])],
        "hypothesis_contract": m1.HYPOTHESIS_CONTRACT,
        "allowed_changes": {k: list(v) for k, v in m1.STRATEGY_GRAMMAR.items()},
    })


def _output(result: dict[str, Any]) -> Any:
    return result.get("response") if result.get("status") == "complete" else None


def _choice(raw: object, request: dict[str, Any], probes: list[dict[str, Any]]) -> tuple[str, PolicySpec]:
    keys = set(m1.CONTINUOUS_DECISION_SCHEMA["required"])
    if not isinstance(raw, dict) or set(raw) != keys or raw["context_sha256"] != request["context_sha256"]:
        raise m1.InvalidWorkerOutput("choice must match the exact decision context and schema")
    evidence = raw["evidence_ids"]
    if (
        not isinstance(evidence, list) or not evidence or not all(isinstance(key, str) for key in evidence)
        or len(set(evidence)) != len(evidence) or not set(evidence) <= set(request["evidence_ids"])
    ):
        raise m1.InvalidWorkerOutput("choice cites evidence outside the revealed decision context")
    m1._validate_prediction(raw["prediction"], None, evidence)
    action, key = raw["action"], raw["policy_hash"]
    incumbent = request["incumbent_policy_hash"]
    if (action == "KEEP" and key == incumbent) or (action == "ABSTAIN" and key is None):
        return action, PolicySpec(**request["measured_policies"][incumbent])
    if action == "ADOPT":
        for probe in probes:
            if probe.get("policy_hash") == key and probe.get("eligible") and probe["evidence_id"] in evidence:
                return action, PolicySpec(**probe["policy"])
    raise m1.InvalidWorkerOutput("choice is not a keep, abstention, or cited eligible measured policy")


def run_replay(
    output: Path, *, warmup: tuple[str, ...], windows: tuple[Window, ...],
    researcher: ResearcherArtifact, approved_plan_sha256: str,
    reveal: Callable[[str], dict[str, Any]], fixture_worker: Callable[..., dict[str, Any]],
    scratch: Path,
) -> dict[str, Any]:
    """Run the locked software exercise. No provider route is available here."""
    plan = plan_replay(warmup, windows, researcher)
    if approved_plan_sha256 != plan["plan_sha256"]:
        raise m1.CampaignBlocked("continuous replay plan differs from the approved digest")
    agent = researcher.agent
    output = Path(output).resolve()
    scratch = Path(scratch).resolve()
    if not scratch.is_dir() or scratch.is_relative_to(output) or output.is_relative_to(scratch):
        raise ValueError("use an existing, separate disposable fixture scratch directory")
    with m1.campaign_lock(output):
        identity = m1.canonical_json_bytes(plan)
        journal = m1.CampaignJournal(output, create_identity=plan if not (output / "events.sqlite3").is_file() else None)
        tape = _Tape(journal)
        observed = tape.consume("campaign_started")
        if observed.get("schema_version") != 1 or m1.canonical_json_bytes(observed.get("identity")) != identity:
            raise m1.CampaignBlocked("continuous journal identity differs from the locked plan")
        return _run(tape, plan, windows, warmup, agent, reveal, fixture_worker, scratch)


def _run(tape, plan, windows, sessions, agent, reveal, worker, scratch):
    start = windows[0].sessions[0]
    schedule = (PolicyActivation(start, P0),)
    control_schedule = schedule
    previous = None
    actions = []
    history = []
    receipts = []
    prior_schedule = schedule
    for index, window in enumerate(windows):
        end = window.sessions[-1]
        intermediate = index + 1 < len(windows)
        sessions += window.sessions
        data = reveal(end)
        try:
            _prefix(data, sessions, windows[:index + 1])
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise m1.CampaignBlocked("invalid revealed input schema or cutoff") from exc
        results = _evaluate(data, schedule, start, end, intermediate)
        control = _evaluate(data, control_schedule, start, end, intermediate)
        if not _complete(results) or not _complete(control):
            tape.record("continuous_incomplete", {
                "window": index, "account_sha256": m1.content_hash(results), "p0_sha256": m1.content_hash(control),
            })
            raise m1.CampaignBlocked("incomplete continuous account or fixed-P0 valuation")
        if previous is not None:
            _check_carry(previous, results, windows[index - 1].sessions[-1], window.sessions[0])
        measured, baseline = _window_metrics(results, window), _window_metrics(control, window)
        feedback = None
        if actions:
            incumbent = _evaluate(data, prior_schedule, start, end, intermediate)
            prediction = actions[-1]["choice"]["prediction"]
            feedback = m1._hypothesis_outcome(
                {"response": {"prediction": prediction}},
                research_utility(_window_metrics(incumbent, window), measured),
            )
        settled = {
            "evidence_id": f"window:{index}:settled", "start": window.sessions[0], "end": end,
            "portfolio": measured, "fixed_p0": baseline, "previous_prediction_outcome": feedback,
        }
        receipt = {
            **settled, "input_prefix_sha256": window.prefix_sha256,
            "account_sha256": m1.content_hash(results), "p0_sha256": m1.content_hash(control),
        }
        tape.record("continuous_settled", receipt)
        receipts.append(receipt)
        previous = results
        if not intermediate:
            break

        incumbent = schedule[-1].policy
        probes = []
        seen = {m1.policy_hash(incumbent)}
        for slot in (1, 2):
            evidence_id = f"window:{index}:probe:{slot}"
            request = _request("continuous_probe", index, settled, history, incumbent, probes, slot)
            raw = _output(tape.dispatch(evidence_id, request, agent, worker, plan["max_dispatches"], scratch))
            parents = {key: PolicySpec(**policy) for key, policy in request["measured_policies"].items()}
            parent, candidate, reason = m1._resolve_sequential_action(raw, request, parents)
            probe = {"evidence_id": evidence_id, "status": "invalid", "reason": reason}
            if candidate is not None:
                key = m1.policy_hash(candidate)
                if key in seen:
                    probe.update(status="duplicate", reason="policy already measured", policy_hash=key)
                else:
                    seen.add(key)
                    args = (data, schedule, window, start, end, intermediate)
                    # Both sidecars enable entries; the settled account may have abstained.
                    parent_metrics = (
                        measured if parent == incumbent and schedule[-1].allow_entries else _probe_metrics(*args, parent)
                    )
                    candidate_metrics = _probe_metrics(*args, candidate)
                    score = research_utility(baseline, candidate_metrics)
                    probe = {
                        "evidence_id": evidence_id, "status": "measured", "policy_hash": key,
                        "parent_policy_hash": m1.policy_hash(parent), "policy": candidate.settings(),
                        "reason": score["reason"], "metrics": candidate_metrics,
                        "eligible": score["reason"] == "eligible",
                        "hypothesis_outcome": m1._hypothesis_outcome(
                            {"response": raw}, research_utility(parent_metrics, candidate_metrics),
                        ),
                    }
            tape.record("continuous_probe", probe)
            probes.append(probe)

        request = _request("continuous_commit", index, settled, history, incumbent, probes)
        raw = _output(tape.dispatch(f"window:{index}:choice", request, agent, worker, plan["max_dispatches"], scratch))
        try:
            action, chosen = _choice(raw, request, probes)
        except m1.InvalidWorkerOutput as exc:
            tape.record("continuous_blocked_choice", {"window": index, "reason": str(exc)})
            raise m1.CampaignBlocked("invalid continuous choice; further revelation is blocked") from exc
        record = {
            "evidence_id": f"window:{index}:committed", "as_of": end,
            "activation": windows[index + 1].sessions[0], "choice": raw, "policy": chosen.settings(),
            "after_settlement_sha256": m1.content_hash(receipt),
        }
        tape.record("continuous_committed", record)
        actions.append(record)
        history.append({
            "evidence_id": record["evidence_id"], "as_of": end, "action": action,
            "prediction": raw["prediction"], "settled_evidence_id": settled["evidence_id"],
            "previous_prediction_outcome": feedback,
        })
        prior_schedule = schedule
        schedule += (PolicyActivation(record["activation"], chosen, allow_entries=action != "ABSTAIN"),)

    terminal = {
        "status": "complete", "plan_sha256": plan["plan_sha256"], "settlement_sha256": m1.content_hash(receipts),
        "commitments_sha256": m1.content_hash(actions), "account_sha256": m1.content_hash(results),
        "fixed_p0_sha256": m1.content_hash(control),
    }
    tape.record("continuous_completed", terminal)
    if tape.next_kind() is not None:
        raise m1.CampaignBlocked("extra event after the verified campaign")
    return {**terminal, "settlements": receipts, "commitments": actions, "account": results, "fixed_p0": control}
