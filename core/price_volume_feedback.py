"""Bounded development-only diagnostic feedback comparison for issue #171."""

from __future__ import annotations

import json
import random
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd

import core.price_volume_agents as m1
from core.price_volume_diagnostics import DIAGNOSTIC_VERSION, diagnostic_delta, project_receipt
from core.price_volume_feedback_memory import (
    MEMORY_ARMS, MEMORY_BYTES, MEMORY_VERSION, STUDY_KIND, ArchivedEvaluation, build_memory_index,
    load_memory_snapshot, read_archived_receipts, retrieve_memory,
)
from core.price_volume_model import _openrouter_schema, budget_reservation, invoke_openrouter
from core.price_volume_research import PolicySpec, load_existing_data, research_prefix_digest, research_utility, retrospective_universe

ARMS = ("aggregate", "enriched")
COMPARISONS = {
    "diagnostics": ARMS,
    "memory": ("enriched", "deterministic"),
    "recent": ("recent", "deterministic"),
}
PAIRS = 3
SLOTS = 4
PANEL = m1.PANEL_RANGES["development"]
STUDY_VERSION = 3
BASELINE_ID = "p0:development"
SCENARIOS = ("base", "stress")
DETAIL_PRIORITY = (
    "signal_features", "exit_counts", "holding_sessions", "trade_pnl_usd", "prior_close_spy_regimes",
    "drawdown", "exposure", "friction_components_usd", "skip_counts", "open_positions",
)
EVIDENCE_GUIDANCE = (
    "Explain why a supplied observation motivates this isolated change. Identify a plausible alternative "
    "explanation or a result that would distinguish it, within the fixed prediction contract. "
    "Describe associations and sparse or incomplete observations with their limitations. "
    "Diagnostic risk ratios use a zero daily target and 252 sessions per year. "
    "Keep prediction.rationale under 1,000 characters including spaces."
)
PROPOSAL_FAILURES = {"malformed_response", "response_too_large", "missing_final_message"}


def _journal(path: Path, identity: dict[str, Any]) -> m1.CampaignJournal:
    if not (path / "events.sqlite3").exists():
        return m1.CampaignJournal(path, create_identity=identity)
    journal = m1.CampaignJournal(path)
    saved = journal.read("campaign_started")[0]["payload"]["identity"]
    if m1.content_hash(saved) != m1.content_hash(identity):
        raise m1.CampaignBlocked(f"study identity changed for {path.name}")
    return journal


def _source_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    study_sources = (
        "core/price_volume_feedback.py", "core/price_volume_diagnostics.py",
        "core/price_volume_feedback_memory.py",
        "core/price_volume_feedback_report.py", "price_volume_feedback.py",
    )
    return m1._campaign_source_hashes() | {name: m1.file_hash(root / name) for name in study_sources}


def _identity(data_root: Path, data: dict[str, Any], pairs: int) -> dict[str, Any]:
    return {
        "kind": STUDY_KIND,
        "version": STUDY_VERSION,
        "diagnostic_version": DIAGNOSTIC_VERSION,
        "data_root": str(data_root),
        "input_hashes": data["input_hashes"],
        "prefix_sha256": research_prefix_digest(data, PANEL[1]),
        "retrospective_universe": retrospective_universe(data),
        "synthetic_fixture": data.get("provenance", {}).get("alpaca_adjustment") == "synthetic",
        "panel": list(PANEL),
        "a0_sha256": m1.agent_hash(m1.BASELINE_AGENT),
        "p0": m1.policy_primitive(PolicySpec()),
        "grammar": m1.STRATEGY_GRAMMAR,
        "source_hashes": _source_hashes(),
        "python_version": sys.version.split()[0],
        "pandas_version": pd.__version__,
        "pairs": pairs,
        "slots_per_pair": SLOTS,
    }


def _evaluate(
    journal: m1.CampaignJournal, experiment_id: str, policy: PolicySpec, data: dict[str, Any],
    *, archived: ArchivedEvaluation | None = None,
) -> dict[str, Any]:
    if archived is None:
        receipts = m1._policy_receipts(
            journal, data=data, policy=policy, start=PANEL[0], end=PANEL[1], receipt_prefix=experiment_id,
        )
    else:
        receipts = read_archived_receipts(archived)
        for scenario, result in receipts.items():
            event_id = f"{experiment_id}:{scenario}"
            source = archived.receipts[scenario]
            payload = {
                "policy_hash": archived.policy_hash, "result": result,
                "source": {"journal_id": archived.journal_id, **source},
            }
            saved = m1._event_once(journal, "policy_evaluation_reused", event_id, payload)
            if saved != {"event_id": event_id, **payload}:
                raise m1.CampaignBlocked(f"replayed receipt reuse differs for {event_id}")
    matches = journal.find("diagnostic_packet", "event_id", experiment_id)
    if matches:
        diagnostics = matches[0]["payload"]["scenarios"]
    else:
        diagnostics = {
            scenario: project_receipt(receipt, receipt_id=f"{experiment_id}:{scenario}", data=data)
            for scenario, receipt in receipts.items()
        }
        m1._event_once(journal, "diagnostic_packet", experiment_id, {"scenarios": diagnostics})
    return {"receipts": receipts, "diagnostics": diagnostics}


def _add_diagnostics(
    fields: dict[str, Any], baseline: dict[str, Any], previous: dict[str, Any] | None,
    evaluations: dict[str, dict[str, Any]], byte_limit: int, *, reserve_memory: bool,
    baseline_id: str = BASELINE_ID, fit_comparisons: bool = False,
) -> dict[str, Any]:
    context = {
        "version": DIAGNOSTIC_VERSION,
        "policy_diagnostics": {},
        "candidate_minus_parent": {},
        "candidate_minus_p0": {},
        "stress_minus_base": {},
        "omitted_details": [],
    }
    fields["diagnostics"] = context
    groups = {baseline_id: baseline["diagnostics"]}
    if previous is not None and previous["valid"]:
        candidate = evaluations[previous["policy_hash"]]["diagnostics"]
        parent = evaluations[previous["parent_policy_hash"]]["diagnostics"]
        groups[previous["evidence_id"]] = candidate
        # Parent measurements can contribute to deltas without creating another
        # history item or widening the proposal's evidence allowlist.
        for scenario in SCENARIOS:
            context["candidate_minus_parent"][scenario] = diagnostic_delta(candidate[scenario], parent[scenario])
            context["candidate_minus_p0"][scenario] = diagnostic_delta(candidate[scenario], groups[baseline_id][scenario])

    details = {}
    for experiment, diagnostics in groups.items():
        context["policy_diagnostics"][experiment] = {
            scenario: {key: value for key, value in packet.items() if key != "details"}
            for scenario, packet in diagnostics.items()
        }
        context["stress_minus_base"][experiment] = diagnostic_delta(diagnostics["stress"], diagnostics["base"])
    # Prefer the measured follow-up evidence. Keep this order explicit because
    # canonical journal JSON sorts keys while a freshly built projection does not.
    for experiment, diagnostics in reversed(tuple(groups.items())):
        # Each detail block holds both cost scenarios for a like-for-like reading.
        for name in DETAIL_PRIORITY:
            details[experiment, name] = {
                scenario: packet["details"][name] for scenario, packet in diagnostics.items()
            }
    context["omitted_details"] = [f"{experiment}/{name}" for experiment, name in details]
    if reserve_memory or fit_comparisons:
        # Use the same diagnostic packing policy in both paired arms.
        comparisons = {
            name: context.pop(name)
            for name in ("candidate_minus_parent", "candidate_minus_p0", "stress_minus_base")
            if context[name]
        }
        context["omitted_details"].extend(comparisons)
        if reserve_memory:
            byte_limit = max(byte_limit - MEMORY_BYTES, _request_size(m1._context(fields)))
        for name, comparison in comparisons.items():
            context[name] = comparison
            context["omitted_details"].remove(name)
            if _request_size(m1._context(fields)) > byte_limit:
                del context[name]
                context["omitted_details"].append(name)
    for (experiment, name), block in details.items():
        for scenario, values in block.items():
            context["policy_diagnostics"][experiment][scenario].setdefault("details", {})[name] = values
        label = f"{experiment}/{name}"
        context["omitted_details"].remove(label)
        if _request_size(m1._context(fields)) > byte_limit:
            for scenario in block:
                summary = context["policy_diagnostics"][experiment][scenario]
                del summary["details"][name]
                if not summary["details"]:
                    del summary["details"]
            context["omitted_details"].append(label)
    return m1._context(fields)


def _request_size(request: dict[str, Any]) -> int:
    return len(m1.canonical_json_bytes({"agent": m1.BASELINE_AGENT, "request": request}))


def _pack_memory(
    request: dict[str, Any], eligible: int, candidates: list[dict[str, Any]], byte_limit: int,
) -> dict[str, Any]:
    if not candidates:
        return request
    packet = {
        "version": MEMORY_VERSION,
        "guidance": "Use these prior measurements within their recorded scope. Cite the evidence used. "
                    "A duplicate records a repeat, and inconclusive work does not refute a hypothesis.",
        "eligible_count": eligible,
        "omitted_count": eligible,
        "items": [],
    }
    request["historical_feedback"] = packet
    evidence = request["evidence_ids"]
    panel_evidence = request["evaluation_packet"]["evidence_ids"]
    for item in candidates:
        evidence_id = item["evidence_id"]
        packet["items"].append(item)
        packet["omitted_count"] -= 1
        evidence.append(evidence_id)
        panel_evidence.append(evidence_id)
        if (len(m1.canonical_json_bytes(packet)) > MEMORY_BYTES
                or _request_size(m1._context(request)) > byte_limit):
            packet["items"].pop()
            packet["omitted_count"] += 1
            evidence.pop()
            panel_evidence.pop()
    if _request_size(m1._context(request)) > byte_limit:
        del request["historical_feedback"]
    return m1._context(request)


def _request(
    *, arm: str, slot: int, data: dict[str, Any], baseline: dict[str, Any],
    previous: dict[str, Any] | None, evaluations: dict[str, dict[str, Any]], byte_limit: int,
    reserve_memory: bool = False,
) -> tuple[dict[str, Any], dict[str, PolicySpec]]:
    p0 = PolicySpec()
    parents = {m1.policy_hash(p0): p0}
    evidence = [f"{BASELINE_ID}:{scenario}" for scenario in SCENARIOS]
    feedback = None
    if previous is not None:
        feedback = previous["summary"]
        evidence.append(previous["evidence_id"])
        if previous["valid"]:
            parents[previous["policy_hash"]] = PolicySpec(**previous["policy"])
    fields = {
        "phase": "sequential_research",
        "packet_version": 1,
        "hypothesis_contract": m1.HYPOTHESIS_CONTRACT,
        "test_rationale_guidance": EVIDENCE_GUIDANCE,
        "proposal_index": slot,
        "panel_id": "development",
        "panel_start": PANEL[0],
        "panel_end": PANEL[1],
        "evaluation_packet": m1._panel_packet(
            panel_id="development", panel=PANEL, data=data, p0_receipts=baseline["receipts"], evidence_ids=evidence,
        ),
        "allowed_parent_policy_hashes": list(parents),
        "evidence_ids": evidence,
        "sequential_feedback": feedback,
    }
    request = (
        _add_diagnostics(fields, baseline, previous, evaluations, byte_limit, reserve_memory=reserve_memory)
        if arm != "aggregate" else m1._context(fields)
    )
    if _request_size(request) > byte_limit:
        raise m1.CampaignBlocked("required feedback packet exceeds the approved request envelope")
    return request, parents


def _record_proposal(
    journal: m1.CampaignJournal, call_id: str, slot: int, parents: dict[str, PolicySpec],
    request: dict[str, Any], result: dict[str, Any], evaluations: dict[str, dict[str, Any]], data: dict[str, Any],
    *, receipt_index: dict[str, ArchivedEvaluation],
) -> dict[str, Any]:
    status = result["status"]
    if status != "complete" and status not in PROPOSAL_FAILURES:
        raise m1.CampaignBlocked(f"worker returned {status} for {call_id}; further inference is blocked")

    raw = result.get("response")
    policy = None
    parent_hash = raw.get("parent_policy_hash") if isinstance(raw, dict) else None
    parent = parents.get(parent_hash) if isinstance(parent_hash, str) else None
    status_reason = status
    if status == "complete":
        if parent is None:
            status_reason = "unavailable_parent"
        else:
            try:
                policy = m1.validate_strategy_proposal(raw, context=request, parent_policy=parent)
                status_reason = "valid"
            except m1.InvalidWorkerOutput as exc:
                status_reason = str(exc)

    candidate_hash = m1.policy_hash(policy) if policy is not None else None
    existing = evaluations.get(candidate_hash)
    duplicate_of = existing["diagnostics"]["base"]["receipt_id"].rsplit(":", 1)[0] if existing else None
    evidence_id = f"proposal:{slot}"
    evaluation = None
    utility = p0_utility = {"comparable": False, "utility": None, "reason": "proposal_not_evaluated"}
    if duplicate_of is not None:
        status_reason = "duplicate_policy"
    elif candidate_hash is not None:
        evaluation = _evaluate(journal, evidence_id, policy, data, archived=receipt_index.get(candidate_hash))
        evaluations[candidate_hash] = evaluation
        utility = research_utility(evaluations[parent_hash]["receipts"], evaluation["receipts"])
        p0_utility = research_utility(evaluations[m1.policy_hash(PolicySpec())]["receipts"], evaluation["receipts"])

    # Invalid model outputs remain in worker_settled. Do not put unvalidated
    # prose or evidence identifiers back into the next request.
    valid = evaluation is not None
    record = {
        "slot": slot,
        "evidence_id": evidence_id,
        "context_sha256": request["context_sha256"],
        "parent_policy_hash": parent_hash if parent is not None else None,
        "policy_hash": candidate_hash,
        "policy": m1.policy_primitive(policy) if policy is not None else None,
        "changes": raw["changes"] if policy is not None else None,
        "valid": valid,
        "structurally_valid": policy is not None,
        "duplicate": duplicate_of is not None,
        "duplicate_of": duplicate_of,
        "reason": status_reason,
        "prediction": raw["prediction"] if valid else None,
        "used_evidence_ids": raw["evidence_ids"] if valid else [],
        "hypothesis_outcome": m1._hypothesis_outcome(result, utility),
        "utility": utility,
        "p0_utility": p0_utility,
    }
    record["summary"] = m1._proposal_summary({
        **record, "evaluation": None if evaluation is None else {"scenarios": evaluation["receipts"]},
    }, slot)
    return m1._event_once(journal, "feedback_proposal", call_id, record)


def _control(
    journal: m1.CampaignJournal, pair: int, data: dict[str, Any], baseline: dict[str, Any],
) -> None:
    p0 = previous = PolicySpec()
    seen = {m1.policy_hash(p0)}
    for slot in range(1, SLOTS + 1):
        # Reach the same one-change neighborhood as the model. Enumerate each
        # policy once so candidates reachable from two parents get one ticket.
        neighbors = {}
        for parent in dict.fromkeys((p0, previous)):
            values = m1.policy_primitive(parent)
            for field, choices in m1.STRATEGY_GRAMMAR.items():
                for value in choices:
                    candidate = PolicySpec(**{**values, field: value})
                    digest = m1.policy_hash(candidate)
                    if digest not in seen:
                        neighbors.setdefault(digest, candidate)
        digest = random.Random(f"issue-171:{pair}:{slot}").choice(sorted(neighbors))
        previous = neighbors[digest]
        seen.add(digest)
        experiment = f"proposal:{slot}"
        result = _evaluate(journal, experiment, previous, data)
        score = research_utility(baseline["receipts"], result["receipts"])
        m1._event_once(journal, "feedback_proposal", experiment, {
            "slot": slot, "evidence_id": experiment, "policy_hash": digest, "policy": m1.policy_primitive(previous),
            "valid": True, "duplicate": False, "p0_utility": score, "utility": score,
        })


def _run_model_arms(
    output: Path, identity: dict[str, Any], data: dict[str, Any], baseline: dict[str, Any],
    worker: Callable[..., dict[str, Any]], runtime: dict[str, Any], memory: sqlite3.Connection,
    receipt_index: dict[str, ArchivedEvaluation],
) -> None:
    run_identity = {**identity, "model_runtime": m1._runtime_identity(runtime)}
    p0_hash = m1.policy_hash(PolicySpec())
    approval = runtime.get("approval")
    comparison = identity["comparison"]
    arms = COMPARISONS[comparison]
    for pair in range(1, identity["pairs"] + 1):
        pair_dir = output / f"pair-{pair}"
        journals = {
            arm: _journal(pair_dir / arm, {**run_identity, "pair": pair, "arm": arm}) for arm in arms
        }
        for journal in journals.values():
            m1._event_once(journal, "feedback_session", "session", {"session_id": uuid4().hex})
        previous: dict[str, Any] = dict.fromkeys(arms)
        evaluations = {arm: {p0_hash: baseline} for arm in arms}
        for slot in range(1, SLOTS + 1):
            order = arms if (pair + slot) % 2 == 0 else arms[::-1]
            for offset, arm in enumerate(order):
                call_id = f"proposal:{slot}"
                journal = journals[arm]
                request_limit = m1.MAX_REQUEST_BYTES
                if approval is not None:
                    # Reserve space for the bound schema and provider framing.
                    request_limit = min(request_limit, approval["input_tokens_per_call"] - 4096)
                request, parents = _request(
                    arm=arm, slot=slot, data=data, baseline=baseline, previous=previous[arm],
                    evaluations=evaluations[arm], byte_limit=request_limit, reserve_memory=comparison != "diagnostics",
                )
                if arm in MEMORY_ARMS:
                    eligible, candidates = retrieve_memory(
                        memory, database=journal.database, slot=slot, previous=previous[arm],
                        previous_change=next(iter((previous[arm] or {}).get("changes") or {}), None),
                        recent=arm == "recent",
                    )
                    request = _pack_memory(request, eligible, candidates, request_limit)
                    trace = {
                        "context_sha256": request["context_sha256"], "eligible_count": eligible,
                        "retrieved": [item["evidence_id"] for item in candidates],
                        "packed": [item["evidence_id"] for item in request.get("historical_feedback", {}).get("items", [])],
                    }
                    saved = m1._event_once(journal, "memory_selected", call_id, trace)
                    if saved != {"event_id": call_id, **trace}:
                        raise m1.CampaignBlocked("replayed memory selection differs from its saved trace")
                call_runtime = runtime
                if approval is not None:
                    if worker is invoke_openrouter:
                        envelope = len(m1.canonical_json_bytes({
                            "agent": m1.BASELINE_AGENT, "request": request, "schema": _openrouter_schema(request),
                        })) + 1024
                        if envelope > approval["input_tokens_per_call"]:
                            raise m1.CampaignBlocked("rendered OpenRouter request and schema exceed the input reservation")
                    global_before = 2 * ((pair - 1) * SLOTS + slot - 1) + offset
                    call_runtime = {
                        **runtime, "approval": {
                            **approval,
                            "prior_dispatch_intents": approval.get("prior_dispatch_intents", 0) + global_before - (slot - 1),
                        },
                    }
                result = m1._dispatch_once(
                    journal, call_id=call_id, agent=deepcopy(m1.BASELINE_AGENT), request=request,
                    runtime=call_runtime, worker=worker,
                )
                previous[arm] = _record_proposal(
                    journal, call_id, slot, parents, request, result, evaluations[arm], data,
                    receipt_index=receipt_index if arm in MEMORY_ARMS else {},
                )


def run_feedback_study(
    output: Path, *, data_root: Path, worker: Callable[..., dict[str, Any]] | None = None,
    model_runtime: dict[str, Any] | None = None, pairs: int | None = None,
    comparison: str = "diagnostics", memory_snapshot: Path | None = None,
) -> None:
    """Run the zero-inference control, and the paired arms if an explicit worker is supplied."""
    output, data_root = output.resolve(), data_root.resolve()
    pairs = PAIRS if pairs is None else pairs
    if type(pairs) is not int or not 1 <= pairs <= PAIRS:
        raise ValueError(f"feedback pair count must be between 1 and {PAIRS}")
    if comparison not in COMPARISONS or comparison == "diagnostics" and memory_snapshot is not None:
        raise ValueError("a memory snapshot requires a memory or recent comparison")
    if output.is_relative_to(data_root) or data_root.is_relative_to(output):
        raise m1.CampaignBlocked("feedback output and development input must be separate directories")

    manifest = json.loads((data_root / "bundle_manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("data_cutoff") != PANEL[1]:
        raise m1.CampaignBlocked(f"development input must be a prepared prefix ending {PANEL[1]}")
    data = load_existing_data(data_root)
    m1._require_panel_input(data, panel_id="development")
    identity = _identity(data_root, data, pairs)
    identity["comparison"] = comparison
    archived = []
    receipt_index = {}
    if memory_snapshot is not None:
        digest, archived = load_memory_snapshot(
            memory_snapshot.resolve(), output=output, identity=identity, receipt_index=receipt_index,
        )
        identity["memory_snapshot_sha256"] = digest
    runtime = None
    if worker is not None:
        runtime = m1._campaign_runtime(Path(__file__).resolve().parents[1], worker, model_runtime)
        approval = runtime.get("approval")
        if approval is not None:
            if worker is invoke_openrouter and not approval.get("model_snapshot"):
                raise m1.CampaignBlocked("the feedback study requires a pinned OpenRouter model snapshot")
            prior = approval.get("prior_dispatch_intents", 0)
            if prior + 2 * pairs * SLOTS > m1.NORMAL_DISPATCH_BUDGET:
                raise m1.CampaignBlocked("the approved dispatch envelope does not fit the paired feedback study")
            budget_reservation(approval, 2 * pairs * SLOTS - 1)

    with m1.campaign_lock(output):
        journal = _journal(output, identity)
        if runtime is not None:
            settings = m1._runtime_identity(runtime)
            saved = m1._event_once(journal, "feedback_model_settings", "A0", {"runtime": settings})
            if saved["runtime"] != settings:
                raise m1.CampaignBlocked("feedback model settings changed")
        baseline = _evaluate(journal, BASELINE_ID, PolicySpec(), data)
        if not m1._p0_is_complete({"development": baseline["receipts"]}):
            raise m1.CampaignBlocked("feedback study requires comparable base and stress P0 receipts")
        for pair in range(1, pairs + 1):
            control = _journal(output / f"pair-{pair}" / "search", {**identity, "pair": pair, "arm": "search"})
            _control(control, pair, data, baseline)
        if worker is not None:
            with closing(sqlite3.connect(":memory:")) as memory:
                build_memory_index(memory, archived)
                _run_model_arms(output, identity, data, baseline, worker, runtime, memory, receipt_index)
