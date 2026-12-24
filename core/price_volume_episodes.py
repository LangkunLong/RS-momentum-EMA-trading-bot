"""Run one bounded M1 research episode with fixed or measured-parent access."""

from __future__ import annotations

import json
import random
import re
import sys
import tempfile
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pandas as pd

import core.price_volume_agents as m1
from core.price_volume_diagnostics import DIAGNOSTIC_VERSION, project_receipt
from core.price_volume_evaluation import EPISODE_DISCOVERY, M1_PAIRED, SCENARIOS, EvaluationProfile, _number
from core.price_volume_feedback import EVIDENCE_GUIDANCE, PROPOSAL_FAILURES, _add_diagnostics, _request_size
from core.price_volume_model import budget_reservation, invoke_openrouter
from core.price_volume_research import (
    INITIAL_EQUITY_USD,
    PolicySpec,
    load_existing_data,
    research_prefix_digest,
    retrospective_universe,
)

MODES = ("fixed-p0", "multi-step")
MAX_SLOTS = sum(len(values) - 1 for values in m1.STRATEGY_GRAMMAR.values())
EPISODE_VERSION = "price-volume-episode/v1"
EXPERIMENT_CONTRACT = "grounded-price-volume/v1"
ATTRIBUTION_CONTRACT = "grounded-price-volume/v2"
ATTRIBUTION_CONTRACTS = (ATTRIBUTION_CONTRACT, m1.ENTRY_CONTRACT)
BASELINE = "p0"
P0 = PolicySpec()
P0_HASH = m1.policy_hash(P0)
ROOT = Path(__file__).resolve().parents[1]
ACTION_REFERENCE = re.compile(r"\b(breakout_sessions|volume_multiplier|exit_sessions)\s*[:=]\s*(-?\d+(?:\.\d+)?)\b")


@dataclass(frozen=True)
class EpisodeSpec:
    start: str
    end: str
    mode: str
    slots: int = 3
    draw_id: str = "1"
    role: str = "development"
    alternative_entry: bool = False

    def __post_init__(self) -> None:
        if type(self.alternative_entry) is not bool or (self.alternative_entry and self.role != "development"):
            raise ValueError("alternative entry is available only in development episodes")
        development_start, development_end = m1.PANEL_RANGES["development"]
        if not all(isinstance(day, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) for day in (self.start, self.end)):
            raise ValueError("episode boundaries must be ISO dates")
        date.fromisoformat(self.start)
        date.fromisoformat(self.end)
        if self.role in ("development", "selection"):
            if not development_start <= self.start < self.end <= development_end:
                raise ValueError("optimizer search requires a panel inside the M1 development window")
        elif self.role != "independent" or not m1.PANEL_RANGES["audit"][1] < self.start < self.end:
            raise ValueError("independent episodes must follow the sealed M1 audit window")
        if self.mode not in MODES or type(self.slots) is not int or not 1 <= self.slots <= MAX_SLOTS:
            raise ValueError(f"choose an episode mode and between 1 and {MAX_SLOTS} slots")
        if not isinstance(self.draw_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.draw_id):
            raise ValueError("draw ID must contain 1–64 letters, digits, dots, underscores or hyphens")


@dataclass(frozen=True)
class ResearcherArtifact:
    """Canonical, immutable researcher text and lineage using the existing M1 identity."""

    contents: bytes

    @classmethod
    def from_agent(cls, agent):
        return cls(m1.canonical_json_bytes(agent))

    def __post_init__(self):
        if type(self.contents) is not bytes:
            raise ValueError("researcher artifact requires canonical JSON bytes")
        agent = self.agent
        if not isinstance(agent, dict) or set(agent) != set(m1.BASELINE_AGENT):
            raise ValueError("researcher artifact requires the M1 instruction, notes and lineage fields")
        if not isinstance(agent["instruction"], str) or not agent["instruction"].strip() or not isinstance(agent["research_notes"], str):
            raise ValueError("researcher artifact requires nonempty instructions and text notes")
        if len((agent["instruction"] + agent["research_notes"]).encode()) > m1.AGENT_CONTENT_BYTES:
            raise ValueError("researcher artifact exceeds the M1 text allowance")
        parent = agent["parent_agent_hash"]
        evidence = agent["evidence_ids"]
        if (
            (parent is not None and (not isinstance(parent, str) or not re.fullmatch(r"[0-9a-f]{64}", parent)))
            or not isinstance(evidence, list) or any(not isinstance(key, str) or not key for key in evidence)
            or len(set(evidence)) != len(evidence) or not isinstance(agent["rationale"], str)
            or self.contents != m1.canonical_json_bytes(agent)
        ):
            raise ValueError("invalid researcher artifact provenance")

    @property
    def agent(self):
        return json.loads(self.contents)

    @property
    def sha256(self):
        return m1.agent_hash(self.agent)


def _measurements(data_root: Path, spec: EpisodeSpec) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = json.loads((data_root / "bundle_manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("data_cutoff") != spec.end:
        raise m1.CampaignBlocked("episode requires a prepared prefix ending on the panel end date")
    data = load_existing_data(data_root)
    m1._require_panel_input(data, panel_id=spec.role, cutoff=spec.end)
    if data["metadata"].get("bundle_kind") != "price_volume_chronological_prefix_v1":
        raise m1.CampaignBlocked("episode requires a prepared chronological research prefix")
    sessions = data["sessions"]
    if spec.role == "independent" and retrospective_universe(data):
        raise m1.CampaignBlocked("independent evaluation requires point-in-time roster coverage")
    if spec.role == "independent" and (data["bars"]["date"] <= m1.PANEL_RANGES["audit"][1]).any():
        raise m1.CampaignBlocked("independent price data and warmup must postdate the sealed M1 audit window")
    if spec.start not in sessions or sessions.index(spec.start) < 200:
        raise m1.CampaignBlocked("episode requires the first panel session and 200 prior warmup sessions")
    source_names = ("core/price_volume_research.py", "core/backtest_fills.py")
    scope = {
        "panel": {
            "id": f"{spec.role}:{spec.start}:{spec.end}", "start": spec.start, "end": spec.end,
            "sessions_sha256": m1.content_hash(list(sessions[sessions.index(spec.start):])),
            "session_count": len(sessions) - sessions.index(spec.start),
            "warmup": "M1 causal pre-start history; initial capital and positions reset at the panel",
            "evidence_scope": spec.role,
        },
        "data": {
            "input_hashes": data["input_hashes"], "prefix_sha256": research_prefix_digest(data, spec.end),
            "retrospective_universe": retrospective_universe(data),
            "synthetic": data.get("provenance", {}).get("alpaca_adjustment") == "synthetic",
        },
        "evaluator": {
            "source_hashes": {name: m1.file_hash(ROOT / name) for name in source_names},
            "python": sys.version.split()[0], "pandas": pd.__version__, "initial_equity": INITIAL_EQUITY_USD,
            "execution": "M1 signal at close, fill at next open, net marked equity, fixed cost scenarios",
        },
    }
    return data, scope


def _source_hashes() -> dict[str, str]:
    files = (
        "core/price_volume_episodes.py", "core/price_volume_evaluation.py", "core/price_volume_diagnostics.py",
        "core/price_volume_feedback.py", "scripts/price_volume_episode_demo.py",
    )
    return m1._campaign_source_hashes() | {name: m1.file_hash(ROOT / name) for name in files}


def _measure(journal, policy, evidence_id, data, scope):
    panel = scope["panel"]
    receipts = m1._policy_receipts(
        journal, data=data, policy=policy, start=panel["start"], end=panel["end"], receipt_prefix=evidence_id,
        receipt_scope_sha256=m1.content_hash(scope),
    )
    bindings = _measurement_bindings(journal, evidence_id, receipts)
    diagnostic_events = journal.find("diagnostic_packet", "event_id", evidence_id)
    if diagnostic_events:
        diagnostics = diagnostic_events[0]["payload"]["scenarios"]
    else:
        diagnostics = {}
        for scenario, raw in receipts.items():
            try:
                diagnostics[scenario] = project_receipt(raw, receipt_id=f"{evidence_id}:{scenario}", data=data)
            except (KeyError, ValueError, TypeError, ArithmeticError):
                # Supplemental paths can be unavailable without changing the receipt scorer's comparison.
                continue
        m1._event_once(journal, "diagnostic_packet", evidence_id, {"scenarios": diagnostics})
    return {"policy": policy, "receipts": receipts, "bindings": bindings, "diagnostics": diagnostics}


def _measurement_bindings(journal, evidence_id, receipts):
    bindings = {}
    for scenario, raw in receipts.items():
        event_id = f"{evidence_id}:{scenario}"
        records = journal.find("policy_evaluated", "event_id", event_id)
        if not records:
            reuse = journal.find("policy_evaluation_reused", "event_id", event_id)[0]["payload"]
            records = journal.find("policy_evaluated", "event_id", reuse["source_event_id"])
        source = records[0]["payload"]
        bindings[scenario] = {
            "receipt_id": event_id, "source_event_id": source["event_id"], "scope_sha256": source["scope_sha256"],
            "result_sha256": source["result_sha256"], "policy_hash": source["policy_hash"], "result": raw,
        }
    return bindings


def _feedback(record):
    return {
        "evidence_id": record["experiment_id"], "status": record["status"], "reason": record["reason"],
        "parent_policy_hash": record["parent_policy_hash"], "candidate_policy_hash": record["candidate_policy_hash"],
        "actual_change": record["actual_change"], "receipt_links": record["receipt_links"],
        "prediction": None if record["prediction"] is None else {
            key: val for key, val in record["prediction"].items() if key != "rationale"
        },
        "hypothesis_outcome": record["hypothesis_outcome"], "grounding": record["grounding"],
        "candidate_vs_parent": _compact_score(record["parent_score"]),
        "candidate_vs_p0": _compact_score(record["p0_score"]),
    }


def _compact_score(score):
    if score is None:
        return None
    return {
        key: score[key] for key in (
            "strategy_status", "legacy_m1_utility", "signed_worst_cagr_gain", "max_drawdown_violation", "guards",
        )
    } | {
        "scenarios": {
            scenario: {
                key: row.get(key) for key in ("cagr_gain", "drawdown_delta", "drawdown_violation", "activity_pass")
            }
            for scenario, row in score["scenario_results"].items()
        },
    }


def _request(identity, slot, data, baseline, records, evaluations):
    spec = identity["spec"]
    panel = identity["measurement_scope"]["panel"]
    available = {P0_HASH: P0}
    cards = [{"policy_hash": P0_HASH, "settings": m1.policy_primitive(P0), "role": "baseline"}]
    for record in records:
        if record["status"] == "valid":
            key = record["candidate_policy_hash"]
            if spec["mode"] == "multi-step":
                available[key] = evaluations[key]["policy"]
            cards.append({
                "policy_hash": key, "settings": record["candidate_policy"],
                "role": "exploratory", "evidence_id": record["experiment_id"],
                "p0_outcome": record["p0_score"]["strategy_status"],
            })
    evidence = [f"{BASELINE}:{scenario}" for scenario in SCENARIOS]
    evidence.extend(card["evidence_id"] for card in cards[1:])
    previous = records[-1] if records else None
    if previous and previous["experiment_id"] not in evidence:
        evidence.append(previous["experiment_id"])
    fields = {
        "phase": "sequential_research", "experiment_contract": identity.get("experiment_contract", EXPERIMENT_CONTRACT),
        "episode_sha256": identity["episode_sha256"], "proposal_index": slot, "slots": spec["slots"],
        "panel_id": panel["id"], "panel_start": panel["start"], "panel_end": panel["end"],
        "evaluation_profile_sha256": identity["strategy_profile"]["profile_sha256"],
        "hypothesis_contract": {
            **m1.HYPOTHESIS_CONTRACT,
            "binding": (
                "In grounding, independently state the parent and one-field edit your prediction is about. "
                "Set prior_tested_field to the actual field shown in sequential_feedback.actual_change, "
                "or null if none. Choose only from allowed_parent_policy_hashes. Measured policy cards are evidence. "
                "The forecast comparator is your chosen parent."
            ),
        },
        "test_rationale_guidance": EVIDENCE_GUIDANCE,
        "evaluation_packet": m1._panel_packet(
            panel_id=panel["id"], panel=(panel["start"], panel["end"]), data=data,
            p0_receipts=baseline["receipts"], evidence_ids=evidence,
        ),
        "allowed_parent_policy_hashes": list(available), "measured_policies": cards,
        "tested_policy_hashes": list(evaluations), "evidence_ids": evidence,
        "sequential_feedback": _feedback(previous) if previous else None,
    }
    if fields["experiment_contract"] in ATTRIBUTION_CONTRACTS:
        fields["hypothesis_contract"]["rationale_max_characters"] = m1.HYPOTHESIS_RATIONALE_CHARACTERS
        fields["hypothesis_contract"]["minimum_effect"] = (
            "Specify a strictly positive minimum effect. Use fractional changes up to 1 for CAGR and drawdown, "
            "or a positive whole number up to 1000 for closed trades."
        )
        fields["hypothesis_contract"]["metric_attribution"] = (
            "When sequential_feedback has a valid measurement, set prior_metric_source_evidence_id to the "
            "experiment ID whose outcomes you are interpreting. Its metrics belong to that experiment, even "
            "when you choose a different parent now. Name the evidence ID beside any quoted prior metric. "
            "Use null when there is no valid prior measurement."
        )
    if fields["experiment_contract"] == m1.ENTRY_CONTRACT:
        packet = fields["evaluation_packet"]
        packet["allowed_changes"] = identity["grammar"]
        packet["entry_rule_guidance"] = (
            "Policy settings without entry_rule use breakout: close above the prior window high. "
            "ema_cross replaces that condition with a close crossing from at or below its EMA to above it. "
            "The EMA span is breakout_sessions, seeded from the oldest of 200 eligible closes. "
            "Both rules use breakout_sessions for the prior-volume window and keep the same volume gate, "
            "market regime, ranking, exit and next-open execution. Changing only entry_rule isolates the mechanism."
        )
    byte_limit = identity.get("request_byte_limit", m1.MAX_REQUEST_BYTES)
    diagnostic_previous = None
    if previous and previous["status"] == "valid" and all(
        set(evaluations[previous[key]]["diagnostics"]) == SCENARIOS.keys()
        for key in ("candidate_policy_hash", "parent_policy_hash")
    ):
        diagnostic_previous = {
            "valid": True, "policy_hash": previous["candidate_policy_hash"],
            "parent_policy_hash": previous["parent_policy_hash"], "evidence_id": previous["experiment_id"],
        }
    request = (
        _add_diagnostics(
            fields, baseline, diagnostic_previous, evaluations, byte_limit,
            reserve_memory=False, baseline_id=BASELINE, fit_comparisons=True,
        )
        if baseline["diagnostics"].keys() == SCENARIOS.keys() else m1._context(fields)
    )
    if _request_size(request) > byte_limit and "diagnostics" in fields:
        diagnostics = fields.pop("diagnostics")
        fields["diagnostics"] = {
            "version": diagnostics["version"], "omitted_details": ["diagnostic_packet_over_request_budget"],
        }
        request = m1._context(fields)
    if _request_size(request) > byte_limit:
        raise m1.CampaignBlocked("required episode request exceeds the 16 KiB envelope")
    return request, available


def _grounding(raw, parent_hash, change, previous, *, attribution=False):
    flags = []
    declared = raw.get("grounding")
    prior_change = previous["actual_change"] if previous else None
    prior_field = prior_change["field"] if prior_change else None
    required = {
        "predicted_parent_policy_hash", "predicted_changes", "prior_tested_field",
    }
    if attribution:
        required.add("prior_metric_source_evidence_id")
    if not isinstance(declared, dict) or set(declared) != required:
        flags.append("missing_or_invalid_grounding")
    else:
        if declared["predicted_parent_policy_hash"] != parent_hash:
            flags.append("prediction_parent_mismatch")
        expected = {change["field"]: change["to"]}
        supplied = declared["predicted_changes"]
        if not isinstance(supplied, dict) or set(supplied) != set(expected) or any(
            type(supplied[key]) not in ((str,) if key == "entry_rule" else (int, float))
            or supplied[key] != expected[key] for key in expected
        ):
            flags.append("prediction_action_mismatch")
        if declared["prior_tested_field"] != prior_field:
            flags.append("prior_action_interpretation_mismatch")
        if attribution:
            source = previous["experiment_id"] if previous and previous["status"] == "valid" else None
            if declared["prior_metric_source_evidence_id"] != source or (
                source is not None and source not in raw["evidence_ids"]
            ):
                flags.append("prior_metric_source_mismatch")
    # An explicit setting for another action can be a legitimate comparison in prose.
    # Flag it for review without using this lexical check as a semantic verdict.
    mentioned = {(field, float(value)) for field, value in ACTION_REFERENCE.findall(raw["prediction"]["rationale"])}
    if mentioned - {(change["field"], change["to"])}:
        flags.append("prose_mentions_other_setting")
    return {"flags": flags, "learning_evidence": "flagged_for_review" if flags else "requires_semantic_review"}


def _resolve_intent(request, result, available, evaluations, previous):
    response = result.get("response")
    status = result["status"]
    if status != "complete" and status not in PROPOSAL_FAILURES:
        raise m1.CampaignBlocked(f"episode worker stopped with {status}")
    proposal = {key: value for key, value in response.items() if key != "grounding"} if isinstance(response, dict) else None
    parent, candidate, reason = (
        m1._resolve_sequential_action(proposal, request, available)
        if status == "complete" else (None, None, status)
    )
    parent_hash = None if parent is None else m1.policy_hash(parent)
    candidate_hash = None if candidate is None else m1.policy_hash(candidate)
    record = {
        "status": "invalid", "reason": reason, "request_sha256": m1.content_hash(request),
        "context_sha256": request["context_sha256"], "parent_policy_hash": parent_hash,
        "candidate_policy_hash": candidate_hash,
        "candidate_policy": None if candidate is None else m1.policy_primitive(candidate),
        "actual_change": None, "proposed_change": None, "prediction": None,
        "declared_grounding": None, "grounding": None, "used_evidence_ids": [],
    }
    if candidate is None:
        return record
    field = next(iter(proposal["changes"]))
    change = {
        "field": field,
        "from": m1.policy_primitive(parent).get(field, parent.entry_rule),
        "to": record["candidate_policy"].get(field, candidate.entry_rule),
    }
    record.update(
        proposed_change=change, prediction=proposal["prediction"], used_evidence_ids=proposal["evidence_ids"],
        declared_grounding=response.get("grounding"), grounding=_grounding(
            response, parent_hash, change, previous, attribution=request["experiment_contract"] in ATTRIBUTION_CONTRACTS,
        ),
    )
    if candidate_hash in evaluations:
        return {**record, "status": "duplicate", "reason": "already_measured_policy"}
    return {**record, "actual_change": change, "status": "authorized", "reason": "authorized"}


def _receipt_links(evaluation):
    return {
        scenario: {key: binding[key] for key in ("receipt_id", "source_event_id", "result_sha256")}
        for scenario, binding in evaluation["bindings"].items()
    }


def _settle_experiment(journal, experiment, data, scope, evaluations, strategy):
    record = {
        **experiment, "parent_score": None, "p0_score": None, "receipt_links": None,
        "hypothesis_outcome": {"verdict": "inconclusive", "signed_effects": {}},
        "promotion_status": "not_evaluated",
    }
    candidate_hash = record["candidate_policy_hash"]
    if record["status"] == "duplicate":
        record["receipt_links"] = {"previous_measurement": _receipt_links(evaluations[candidate_hash])}
    if record["status"] != "authorized":
        return record
    candidate = _measure(journal, PolicySpec(**record["candidate_policy"]), record["experiment_id"], data, scope)
    parent = evaluations[record["parent_policy_hash"]]
    p0 = evaluations[P0_HASH]
    parent_score = _compare(strategy, scope, parent, candidate)
    score = parent_score if parent is p0 else _compare(strategy, scope, p0, candidate)
    evaluations[candidate_hash] = candidate
    verdict_input = {
        "comparable": parent_score["comparable"],
        "scenarios": {
            key: {
                f"{role}_{metric}": row[role]["metrics"][metric]
                for role in ("candidate", "reference") for metric in ("cagr", "max_drawdown", "closed_trade_count")
            }
            for key, row in parent_score["scenario_results"].items() if row["comparable"]
        },
    }
    return {
        **record, "status": (
            "valid" if score["comparable"] and parent_score["comparable"] else
            "invalid" if "invalid" in (score["strategy_status"], parent_score["strategy_status"]) else "incomplete"
        ),
        "reason": score["strategy_status"], "parent_score": parent_score, "p0_score": score,
        "hypothesis_outcome": m1._hypothesis_outcome({"response": record}, verdict_input),
        "receipt_links": {"candidate": _receipt_links(candidate), "parent": _receipt_links(parent), "p0": _receipt_links(p0)},
    }


def _compare(profile, scope, reference, candidate):
    return profile.evaluate(
        profile=profile.pin(), scope=scope, reference_policy=reference["policy"], candidate_policy=candidate["policy"],
        reference_receipts=reference["bindings"], candidate_receipts=candidate["bindings"],
    )


def _record_once(journal, event_type, event_id, payload):
    event = m1._event_once(journal, event_type, event_id, payload)
    if m1.content_hash(event) != m1.content_hash({"event_id": event_id, **payload}):
        raise m1.CampaignBlocked(f"{event_type} no longer matches the saved {event_id}")
    return event


def run_episode(
    output: Path, *, data_root: Path, spec: EpisodeSpec, worker, researcher_id: str,
    approval: dict[str, Any] | None = None, strategy_profile: EvaluationProfile = M1_PAIRED,
    researcher_profile: EvaluationProfile = EPISODE_DISCOVERY, approved_plan: dict[str, Any] | None = None,
    researcher: ResearcherArtifact | None = None, researcher_byte_budget: int | None = None,
    comparison_task: str | None = None, comparison_arm: str | None = None,
) -> dict[str, Any]:
    """Run or resume a logical episode. Uncertain calls stay journaled and halt progress."""
    output, data_root = output.resolve(), data_root.resolve()
    if output == data_root or output in data_root.parents or data_root in output.parents or output == ROOT:
        raise m1.CampaignBlocked("episode output must be separate from the repository root and input data")
    data, scope = _measurements(data_root, spec)
    source_hashes = _source_hashes()
    if spec.alternative_entry and (researcher is not None or comparison_task is not None):
        raise m1.CampaignBlocked("alternative-entry episodes use frozen A0")
    entry_contract = m1.ENTRY_CONTRACT if spec.alternative_entry else None
    agent = m1.BASELINE_AGENT if researcher is None else researcher.agent
    artifact_sha256 = m1.agent_hash(agent)
    artifact_size = len(m1.canonical_json_bytes(agent))
    byte_budget = artifact_size if researcher_byte_budget is None else researcher_byte_budget
    if artifact_size > byte_budget:
        raise m1.CampaignBlocked("researcher artifact exceeds its registered request allowance")
    if worker is invoke_openrouter:
        if (scope["data"]["synthetic"] and not spec.alternative_entry
                or not approval or not approval.get("model_snapshot") or not approved_plan):
            raise m1.CampaignBlocked("OpenRouter requires an approved plan, a dated model and eligible development data")
        if comparison_task is not None:
            task = approved_plan["tasks"].get(comparison_task)
            if (
                task is None or task["measurement_scope"] != scope or task["data_root"] != str(data_root)
                or approved_plan["episode_source_hashes"] != source_hashes or approved_plan["slots"] != spec.slots
                or spec.draw_id not in task["draws"] or spec.mode != "multi-step"
                or approved_plan["proposal_approval"] != approval or approved_plan["strategy_profile"] != strategy_profile.pin()
                or approved_plan["researcher_profile"] != researcher_profile.pin()
                or comparison_arm not in ("a0", "m1", "gepa") or researcher is None
                or byte_budget != approved_plan["researcher_byte_budget"]
                or output != Path(approved_plan["output"]) / comparison_arm / artifact_sha256 / comparison_task / spec.draw_id
            ):
                raise m1.CampaignBlocked("episode no longer matches its approved optimizer task")
            budget_reservation(approval, spec.slots - 1)
        elif (
            approved_plan["measurement_scope"] != scope or approved_plan["source_hashes"] != source_hashes
            or approved_plan["slots_per_mode"] != spec.slots or approved_plan["draw_id"] != spec.draw_id
            or approved_plan["model_approval"] != approval or approved_plan["strategy_profile"] != strategy_profile.pin()
            or approved_plan["researcher_profile"] != researcher_profile.pin()
            or approved_plan.get("experiment_contract") != entry_contract
            or output != Path(approved_plan["output"]) / spec.mode or researcher is not None
        ):
            raise m1.CampaignBlocked("episode no longer matches its approved paired plan")
        else:
            budget_reservation(approval, 2 * spec.slots - 1)
    elif approval is not None:
        raise m1.CampaignBlocked("the approved OpenRouter budget must use the pinned transport")
    runtime = m1._campaign_runtime(ROOT, worker, {"approval": approval})
    runtime["worker_dir_factory"] = lambda: Path(tempfile.mkdtemp(prefix=".episode-worker-", dir=output))

    def dispatch_worker(agent, request, **kwargs):
        return worker(deepcopy(agent), deepcopy(request), **kwargs)

    spec_settings = asdict(spec)
    del spec_settings["alternative_entry"]  # The experiment contract pins the opt-in.
    identity = {
        "kind": EPISODE_VERSION, "spec": spec_settings, "measurement_scope": scope,
        "strategy_profile": strategy_profile.pin(), "researcher_profile": researcher_profile.pin(),
        "source_hashes": source_hashes, "a0_sha256": m1.agent_hash(m1.BASELINE_AGENT),
        "memory": "off", "diagnostic_version": DIAGNOSTIC_VERSION, "grammar": m1.STRATEGY_GRAMMAR,
        "runtime": m1._runtime_identity(runtime), "researcher_id": researcher_id,
    }
    if entry_contract:
        identity.update(experiment_contract=entry_contract, grammar=m1.ENTRY_GRAMMAR)
    if researcher is not None:
        identity.update(
            researcher_artifact=agent, researcher_artifact_sha256=artifact_sha256,
            experiment_contract=ATTRIBUTION_CONTRACT, request_byte_limit=(
                m1.MAX_REQUEST_BYTES - byte_budget + len(m1.canonical_json_bytes(m1.BASELINE_AGENT))
            ), comparison_task=comparison_task, comparison_arm=comparison_arm,
        )
    identity["episode_sha256"] = m1.content_hash(identity)
    with m1.campaign_lock(output):
        if (output / "events.sqlite3").is_file():
            journal = m1.CampaignJournal(output)
            if m1.content_hash(journal.read("campaign_started")[0]["payload"]["identity"]) != m1.content_hash(identity):
                raise m1.CampaignBlocked("episode identity changed; resume requires the same inputs, profiles and budget")
        else:
            journal = m1.CampaignJournal(output, create_identity=identity)

        slot = 0
        try:
            baseline = _measure(journal, P0, BASELINE, data, scope)
            baseline_score = _compare(strategy_profile, scope, baseline, baseline)
            _record_once(journal, "episode_baseline", BASELINE, {
                "receipt_links": _receipt_links(baseline), "score": baseline_score,
            })
            if not baseline_score["comparable"]:
                raise m1.CampaignBlocked("P0 lacks a comparable measurement pair")
            evaluations = {P0_HASH: baseline}
            records = []
            for slot in range(1, spec.slots + 1):
                experiment_id = f"experiment:{slot}"
                request, available = _request(identity, slot, data, baseline, records, evaluations)
                result = m1._dispatch_once(
                    journal, call_id=experiment_id, agent=agent, request=request,
                    worker=dispatch_worker, runtime=runtime, comparison_limit=spec.slots,
                )
                previous = records[-1] if records else None
                intent = _record_once(journal, "episode_experiment_intent", experiment_id, {
                    "experiment_id": experiment_id, "slot": slot,
                    **_resolve_intent(request, result, available, evaluations, previous),
                })
                record = _settle_experiment(journal, intent, data, scope, evaluations, strategy_profile)
                records.append(_record_once(journal, "episode_experiment", experiment_id, record))
            _record_once(journal, "episode_completed", "complete", {"slots": spec.slots})
        except (m1.CampaignBlocked, m1.UncertainDispatch, KeyboardInterrupt) as exc:
            reason = str(exc) or "operator_interrupted"
            key = m1.content_hash({"slot": slot, "reason": reason})
            _record_once(journal, "episode_interrupted", key, {"slot": slot, "reason": reason})

        report = episode_report(output, researcher_profile=researcher_profile)
        report_file = output / ".report.json.tmp"
        report_file.write_bytes(m1.canonical_json_bytes(report))
        report_file.replace(output / "report.json")
        return report


def _worker_usage(journal, worker_kind):
    intents = journal.read("dispatch_intent")
    settlements = journal.read("worker_settled") + journal.read("worker_failed")
    results = {event["payload"]["call_id"]: event["payload"]["result"] for event in settlements}
    calls = []
    for event in intents:
        intent = event["payload"]
        result = results.get(intent["call_id"], {})
        usage = result.get("usage")
        try:
            m1._require_metered_result(result, intent["call_id"])
        except m1.CampaignBlocked:
            usage = None
        try:
            cost = Decimal(result["provider_cost_usd"])
            if not cost.is_finite() or cost < 0:
                cost = None
        except (KeyError, TypeError, InvalidOperation):
            cost = None
        latency = result.get("elapsed_seconds")
        calls.append({
            "call_id": intent["call_id"], "request_sha256": intent["request_sha256"],
            "status": result.get("status", "unsettled"), "usage": usage,
            "provider_cost_usd": None if cost is None else str(cost),
            "elapsed_seconds": latency if _number(latency) and latency >= 0 else None,
            "provider": result.get("provider"), "provider_response_id": result.get("provider_response_id"),
            "reservation": intent["budget_reservation"],
        })
    return {
        "usage_source": "openrouter" if worker_kind == "openrouter" else "scripted_worker",
        "dispatches": len(intents), "settled": len(results),
        "provider_dispatch_intents": len(intents) if worker_kind == "openrouter" else 0,
        "unknown_token_calls": sum(call["usage"] is None for call in calls),
        "known_tokens": m1._usage_totals([call for call in calls if call["usage"] is not None]),
        "unknown_cost_calls": sum(call["provider_cost_usd"] is None for call in calls),
        "known_cost_usd": str(sum((Decimal(call["provider_cost_usd"]) for call in calls if call["provider_cost_usd"] is not None), Decimal(0))),
        "unknown_latency_calls": sum(call["elapsed_seconds"] is None for call in calls),
        "known_worker_seconds": sum(call["elapsed_seconds"] for call in calls if call["elapsed_seconds"] is not None),
        "calls": calls,
    }


def episode_report(output: Path, *, researcher_profile: EvaluationProfile = EPISODE_DISCOVERY) -> dict[str, Any]:
    journal = m1.CampaignJournal(output)
    identity = journal.read("campaign_started")[0]["payload"]["identity"]
    if identity.get("kind") != EPISODE_VERSION or identity["researcher_profile"] != researcher_profile.pin():
        raise m1.CampaignBlocked("cannot report an incompatible episode or researcher profile")
    record_events = journal.read("episode_experiment")
    records = [event["payload"] for event in record_events]
    completed = bool(journal.read("episode_completed"))
    interruptions = [event["payload"] for event in journal.read("episode_interrupted")]
    status = "complete" if completed else "interrupted" if interruptions else "unfinished"
    baseline = journal.read("episode_baseline")
    executed = journal.read("policy_evaluated")
    reused = journal.read("policy_evaluation_reused")
    return {
        "report_version": "price-volume-episode-report/v1", "identity": identity,
        "status": status, "interruptions": interruptions,
        "baseline": baseline[0]["payload"] if baseline else None, "experiments": records,
        "researcher_evaluation": researcher_profile.evaluate(
            profile=researcher_profile.pin(), strategy_profile=identity["strategy_profile"],
            slots=identity["spec"]["slots"], records=records, status=status,
            scope_sha256=m1.content_hash(identity["measurement_scope"]),
        ),
        "resources": {
            "offered_slots": identity["spec"]["slots"], "settled_experiments": len(records),
            "executed_scenario_backtests": len(executed), "cached_scenario_backtests": len(reused),
            "baseline_scenario_backtests": sum(event["payload"]["event_id"].startswith(f"{BASELINE}:") for event in executed),
            "model": _worker_usage(journal, identity["runtime"]["worker_kind"]),
        },
    }


def compare_episode_reports(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    a, b = (report["identity"] for report in (left, right))
    keys = (
        "kind", "measurement_scope", "strategy_profile", "researcher_profile", "memory", "a0_sha256",
        "diagnostic_version", "source_hashes",
    )
    if (
        any(a[key] != b[key] for key in keys) or a["spec"]["slots"] != b["spec"]["slots"]
        or left["report_version"] != right["report_version"]
        or any(a.get(key) != b.get(key) for key in ("experiment_contract", "request_byte_limit"))
    ):
        raise ValueError("episode comparison requires matching evaluation profiles, task, context and slot budget")
    results = [report["researcher_evaluation"] for report in (left, right)]
    m1_a, m1_b = [result["best_eligible_m1_gain"] for result in results]
    shadow_a, shadow_b = [result["best_observed_shadow_key"] for result in results]
    comparable = all(result["comparable"] for result in results)
    return {
        "left_episode": a["episode_sha256"], "right_episode": b["episode_sha256"],
        "m1_difference_right_minus_left": m1_b - m1_a if comparable else None,
        "shadow_comparison": (
            None if not comparable or shadow_a is None or shadow_b is None else
            "tie" if shadow_a == shadow_b else "right_wins" if shadow_b > shadow_a else "left_wins"
        ),
    }


def worker_response(request, parent_hash, changes, rationale, *, direction="increase", minimum_effect=0.001):
    """Build a deterministic worker envelope for fixture and seeded controls."""
    previous = request["sequential_feedback"]
    previous_change = previous["actual_change"] if previous else None
    response = {
        "status": "complete", "usage": {"input_tokens": 1, "output_tokens": 1, "cached_input_tokens": 0},
        "provider_cost_usd": "0", "elapsed_seconds": 0,
        "response": {
            "parent_policy_hash": parent_hash, "context_sha256": request["context_sha256"], "changes": changes,
            "evidence_ids": [previous["evidence_id"]] if previous else request["evidence_ids"][:1],
            "prediction": {
                "metric": "cagr", "direction": direction, "minimum_effect": minimum_effect, "rationale": rationale,
                "prior_verdict": previous["hypothesis_outcome"]["verdict"] if previous else None,
            },
            "grounding": {
                "predicted_parent_policy_hash": parent_hash, "predicted_changes": changes,
                "prior_tested_field": previous_change["field"] if previous_change else None,
            },
        },
    }
    if request["experiment_contract"] in ATTRIBUTION_CONTRACTS:
        response["response"]["grounding"]["prior_metric_source_evidence_id"] = (
            previous["evidence_id"] if previous and previous["status"] == "valid" else None
        )
    return response


def seeded_worker(seed: int):
    """Uniform over distinct reachable, unmeasured configurations, using no scores."""
    def choose(agent, request, *, runtime, worker_dir):
        choices = {}
        tried = set(request["tested_policy_hashes"])
        allowed = set(request["allowed_parent_policy_hashes"])
        for parent in request["measured_policies"]:
            if parent["policy_hash"] not in allowed:
                continue
            settings = parent["settings"]
            for field, values in request["evaluation_packet"]["allowed_changes"].items():
                for value in values:
                    policy = PolicySpec(**(settings | {field: value}))
                    key = m1.policy_hash(policy)
                    if key not in tried:
                        choices.setdefault(key, (parent["policy_hash"], {field: value}))
        rng = random.Random(f"{seed}:{request['proposal_index']}")
        parent_hash, changes = choices[rng.choice(sorted(choices))]
        return worker_response(request, parent_hash, changes, "Seeded search reference; nominal forecast.")
    return choose


def plan_openrouter_pair(output: Path, data_root: Path, spec: EpisodeSpec, approval: dict[str, Any]) -> dict[str, Any]:
    """Bind both arms, the aggregate allowance and the exact dataset before inference."""
    if approval.get("provider") != "openrouter" or not approval.get("model_snapshot"):
        raise m1.CampaignBlocked("the smoke plan requires an exact OpenRouter provider endpoint and dated model")
    output, data_root = output.resolve(), data_root.resolve()
    if output == ROOT or output.is_relative_to(data_root) or data_root.is_relative_to(output):
        raise m1.CampaignBlocked("smoke output must be separate from the repository root and input data")
    _, scope = _measurements(data_root, spec)
    if scope["data"]["synthetic"] and not spec.alternative_entry:
        raise m1.CampaignBlocked("the model feasibility test requires a historical development prefix")
    dispatches = 2 * spec.slots
    reservation = budget_reservation(approval, dispatches - 1)
    order = MODES if int(m1.content_hash(spec.draw_id), 16) % 2 == 0 else MODES[::-1]
    plan = {
        "plan_version": "price-volume-episode-smoke/v1", "output": str(output), "data_root": str(data_root),
        "panel": scope["panel"], "measurement_scope": scope, "source_hashes": _source_hashes(),
        "draw_id": spec.draw_id, "mode_order": list(order), "slots_per_mode": spec.slots,
        "strategy_profile": M1_PAIRED.pin(), "researcher_profile": EPISODE_DISCOVERY.pin(),
        "a0_sha256": m1.agent_hash(m1.BASELINE_AGENT), "memory": "off",
        "model_approval": approval, "reasoning_effort": "medium",
        "dispatch_limit": dispatches, "reservation_per_call": reservation,
        "max_inference_usd": str(dispatches * Decimal(reservation["cost_upper_bound_usd"])),
    }
    if spec.alternative_entry:
        plan["experiment_contract"] = m1.ENTRY_CONTRACT
    return {**plan, "plan_sha256": m1.content_hash(plan)}


def run_openrouter_pair(
    output: Path, data_root: Path, spec: EpisodeSpec, approval: dict[str, Any], *, approved_plan_sha256: str,
) -> dict[str, Any]:
    plan = plan_openrouter_pair(output, data_root, spec, approval)
    if not approved_plan_sha256 or plan["plan_sha256"] != approved_plan_sha256:
        raise m1.CampaignBlocked("the approved smoke plan does not match the current task, source, output or budget")
    reports = {}
    with m1.campaign_lock(output):
        for mode in plan["mode_order"]:
            arm = EpisodeSpec(spec.start, spec.end, mode, spec.slots, spec.draw_id, alternative_entry=spec.alternative_entry)
            reports[mode] = run_episode(
                output / mode, data_root=data_root, spec=arm, worker=invoke_openrouter, approval=approval,
                researcher_id=f"approved-openrouter:{approved_plan_sha256}", approved_plan=plan,
            )
            if reports[mode]["status"] != "complete":
                break
        complete = len(reports) == 2 and all(report["status"] == "complete" for report in reports.values())
        report = {
            "plan": plan, "status": "complete" if complete else "interrupted", "arms": reports,
            "comparison": compare_episode_reports(*(reports[mode] for mode in MODES)) if complete else None,
        }
        temporary = output / ".comparison.json.tmp"
        temporary.write_bytes(m1.canonical_json_bytes(report))
        temporary.replace(output / "comparison.json")
    return report
