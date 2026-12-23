"""Admit and retrieve immutable development episodes from feedback study journals."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import core.price_volume_agents as m1
from core.price_volume_diagnostics import DIAGNOSTIC_VERSION
from core.price_volume_research import BASE_COST_SCENARIO, STRESS_COST_SCENARIO, PolicySpec, _scenario_dict

STUDY_KIND = "issue_171_diagnostic_feedback"
MEMORY_VERSION = 1
MEMORY_BYTES = 3 * 1024
MAX_CANDIDATES = 8
MEMORY_ARMS = ("deterministic", "recent")
SOURCE_ARMS = ("aggregate", "enriched", "history", *MEMORY_ARMS)
SCENARIOS = {
    scenario.scenario_id: _scenario_dict(scenario) for scenario in (BASE_COST_SCENARIO, STRESS_COST_SCENARIO)
}
NEGATIVE_FINDINGS = frozenset({"refuted", "duplicate", "no_gated_gain"})


@dataclass(frozen=True)
class ArchivedEvaluation:
    database: Path
    journal_id: str
    policy_hash: str
    receipts: dict[str, dict[str, Any]]


def _scope(identity: dict[str, Any]) -> dict[str, Any]:
    """Identify comparable evidence independently of paths, run and model settings."""
    return {
        **{key: identity[key] for key in (
            "panel", "input_hashes", "prefix_sha256", "retrospective_universe",
            "synthetic_fixture", "a0_sha256", "p0", "grammar", "diagnostic_version",
        )},
        "source_hashes": {name: identity["source_hashes"][name] for name in (
            "core/backtest_fills.py", "core/price_volume_research.py",
            "core/price_volume_diagnostics.py",
        )},
    }


def _evidence_id(journal_id: str, proposal_id: str) -> str:
    return "memory:" + m1.content_hash([journal_id, proposal_id])


def _measured_receipt(sequence: int, payload: dict[str, Any], scope: dict[str, Any]) -> dict[str, Any]:
    result = payload["result"]
    scenario = result["scenario"]["scenario_id"]
    if (
        [result["start"], result["end"]] != scope["panel"]
        or result["input_hashes"] != scope["input_hashes"]
        or result["scenario"] != SCENARIOS.get(scenario)
        or m1.policy_hash(PolicySpec(**result["policy"])) != payload["policy_hash"]
        or not payload["event_id"].endswith(f":{scenario}")
    ):
        raise ValueError("historical receipt is outside its declared development scope")
    return {
        "sequence": sequence,
        "receipt_id": payload["event_id"],
        "receipt_sha256": m1.content_hash(result),
        "policy_hash": payload["policy_hash"],
        "status": result["status"],
    }


def _project(
    *, sequence: int, proposal: dict[str, Any], journal_id: str, scope: dict[str, Any],
    request: dict[str, Any], result: dict[str, Any], policies: dict[str, PolicySpec],
    receipts: dict[str, dict[str, Any]], diagnostics: dict[str, Any],
) -> dict[str, Any]:
    proposal_id = proposal["event_id"]
    slot = proposal["slot"]
    if (
        request["phase"] != "sequential_research"
        or request["panel_id"] != "development"
        or [request["panel_start"], request["panel_end"]] != scope["panel"]
        or request["evaluation_packet"]["data_hashes"] != scope["input_hashes"]
        or request["proposal_index"] != slot
        or proposal_id != f"proposal:{slot}"
        or request["context_sha256"] != proposal["context_sha256"]
        or m1._context(request) != request
    ):
        raise ValueError("historical proposal is outside its declared development scope")
    valid, duplicate = proposal["valid"], proposal["duplicate"]
    if (valid and duplicate) or proposal["structurally_valid"] != (valid or duplicate):
        raise ValueError("historical proposal has inconsistent validation status")
    prediction = changes = None
    if proposal["structurally_valid"]:
        response = result["response"]
        parent = policies[proposal["parent_policy_hash"]]
        if proposal["parent_policy_hash"] not in request["allowed_parent_policy_hashes"]:
            raise ValueError("historical proposal used an unavailable parent")
        policy = m1.validate_strategy_proposal(response, context=request, parent_policy=parent)
        if m1.policy_hash(policy) != proposal["policy_hash"] or m1.policy_primitive(policy) != proposal["policy"]:
            raise ValueError("historical proposal policy does not match its settled response")
        changes = response["changes"]
        # Carry the typed claim. The original rationale remains in worker_settled.
        prediction = {key: response["prediction"][key] for key in ("metric", "direction", "minimum_effect")}
        policies[proposal["policy_hash"]] = policy

    outcome = proposal["hypothesis_outcome"]
    utility = proposal["utility"]
    if m1._hypothesis_outcome(result, utility) != outcome:
        raise ValueError("historical verdict does not match its precommitted prediction and recorded comparison")

    measurements = {}
    if proposal["valid"]:
        for scenario in SCENARIOS:
            receipt = receipts[f"{proposal_id}:{scenario}"]
            packet = diagnostics[scenario]
            if (
                receipt["policy_hash"] != proposal["policy_hash"]
                or packet["receipt_id"] != receipt["receipt_id"]
                or packet["receipt_sha256"] != receipt["receipt_sha256"]
                or packet["version"] != scope["diagnostic_version"]
            ):
                raise ValueError("historical diagnostic does not match its evaluation receipt")
            coverage = packet["coverage"]
            measurements[scenario] = {
                "receipt_id": receipt["receipt_id"],
                "sequence": receipt["sequence"],
                "receipt_sha256": receipt["receipt_sha256"],
                "status": receipt["status"],
                "missing_sessions": coverage["missing_sessions"],
                "sparse_trade_sample": coverage["sparse_trade_sample"],
            }

    if proposal["duplicate"]:
        finding = "duplicate"
    elif not proposal["structurally_valid"]:
        finding = "invalid_proposal" if result["status"] == "complete" else "invalid_worker_output"
    elif not utility["comparable"] or not proposal["p0_utility"]["comparable"]:
        finding = "incomplete_measurement"
    elif outcome["verdict"] == "rejected":
        finding = "refuted"
    elif proposal["p0_utility"]["utility"] == 0:
        finding = "no_gated_gain"
    else:
        finding = "supported"

    duplicate_of = proposal["duplicate_of"]
    return {
        "evidence_id": _evidence_id(journal_id, proposal_id),
        "source": {
            "journal_id": journal_id, "event_id": proposal_id, "sequence": sequence,
            "payload_sha256": m1.content_hash(proposal),
        },
        "scope": {"panel": scope["panel"], "retrospective_universe": scope["retrospective_universe"]},
        "finding": finding,
        "parent_policy_hash": proposal["parent_policy_hash"] if prediction is not None else None,
        "policy_hash": proposal["policy_hash"],
        "changes": changes,
        "prediction": prediction,
        "hypothesis_outcome": outcome,
        "p0_utility": proposal["p0_utility"]["utility"],
        "duplicate_of": duplicate_of if duplicate_of in (None, "p0:development") else _evidence_id(journal_id, duplicate_of),
        "receipts": measurements,
    }


def _read_source(
    database: Path, *, through: int | None = None, before_slot: int | None = None,
    expected_scope: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], tuple[str | None, str | None]]:
    """Read only the authorized source prefix inside one read transaction."""
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            started = connection.execute(
                "SELECT payload_json FROM events WHERE sequence=1 AND event_type='campaign_started'",
            ).fetchone()
            start = json.loads(started[0]) if started else {}
            identity = start.get("identity", {})
            if (
                start.get("schema_version") != 1
                or identity.get("kind") != STUDY_KIND
                or identity.get("version") not in (1, 2, 3)
                or identity.get("arm") not in SOURCE_ARMS
                or identity.get("panel") != list(m1.PANEL_RANGES["development"])
                or identity.get("diagnostic_version") != DIAGNOSTIC_VERSION
                or identity.get("a0_sha256") != m1.agent_hash(m1.BASELINE_AGENT)
            ):
                raise ValueError("memory source must be an A0 development feedback model-arm journal")
            scope = _scope(identity)
            runtime = identity.get("python_version"), identity.get("pandas_version")
            if expected_scope is not None and m1.content_hash(scope) != m1.content_hash(expected_scope):
                raise ValueError("memory source does not match the study's data and evaluator scope")

            if through is None:
                through, = connection.execute(
                    "SELECT max(sequence) FROM events WHERE event_type='feedback_proposal'"
                    " AND (? IS NULL OR json_extract(payload_json, '$.slot') < ?)",
                    (before_slot, before_slot),
                ).fetchone()
            if through is None and before_slot is not None:
                return {}, [], runtime
            boundary = connection.execute("SELECT event_type FROM events WHERE sequence=?", (through,)).fetchone()
            if boundary != ("feedback_proposal",):
                raise ValueError("memory source cutoff must be a finalized proposal event")

            digest = hashlib.sha256()
            p0 = PolicySpec(**scope["p0"])
            policies = {m1.policy_hash(p0): p0}
            intents, settlements, receipts, packets = {}, {}, {}, {}
            records = []
            journal_id = None
            for sequence, kind, body in connection.execute(
                "SELECT sequence, event_type, payload_json FROM events WHERE sequence <= ? ORDER BY sequence", (through,),
            ):
                digest.update(f"{sequence}:{kind}:{len(body)}\n".encode())
                digest.update(body.encode())
                if kind not in {
                    "feedback_session", "dispatch_intent", "worker_settled",
                    "policy_evaluated", "policy_evaluation_reused", "diagnostic_packet", "feedback_proposal",
                }:
                    continue
                payload = json.loads(body)
                if kind == "feedback_session":
                    if journal_id is not None:
                        raise ValueError("memory source changed its session identity")
                    journal_id = m1.content_hash([start, payload["session_id"]])
                elif kind == "dispatch_intent":
                    if m1.content_hash(payload["request"]) != payload["request_sha256"]:
                        raise ValueError("historical dispatch request hash does not match")
                    intents[payload["call_id"]] = payload
                elif kind == "worker_settled":
                    settlements[payload["call_id"]] = payload["result"]
                elif kind == "policy_evaluated":
                    receipts[payload["event_id"]] = _measured_receipt(sequence, payload, scope)
                elif kind == "policy_evaluation_reused" and "result" in payload:
                    receipt = _measured_receipt(sequence, payload, scope)
                    if receipt["receipt_sha256"] != payload["source"]["receipt_sha256"]:
                        raise ValueError("reused receipt differs from its source")
                    receipts[payload["event_id"]] = receipt
                elif kind == "diagnostic_packet":
                    packets[payload["event_id"]] = payload["scenarios"]
                elif kind == "feedback_proposal":
                    event_id = payload["event_id"]
                    intent = intents.pop(event_id)
                    result = settlements.pop(event_id)
                    m1._require_metered_result(result, event_id)
                    if intent["agent_hash"] != scope["a0_sha256"]:
                        raise ValueError("historical proposal did not use frozen A0")
                    # Older journals have no explicit session ID. Their first
                    # settlement anchors a stable namespace across copies and later snapshots.
                    if journal_id is None:
                        journal_id = m1.content_hash([start, event_id, result])
                    records.append(_project(
                        sequence=sequence, proposal=payload, journal_id=journal_id, scope=scope,
                        request=intent["request"], result=result, policies=policies, receipts=receipts,
                        diagnostics=packets.pop(event_id, {}),
                    ))
                    for scenario in SCENARIOS:
                        receipts.pop(f"{event_id}:{scenario}", None)
            return (
                {"through_sequence": through, "journal_id": journal_id, "prefix_sha256": digest.hexdigest()},
                records, runtime,
            )
    except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
        raise m1.CampaignBlocked(f"cannot admit memory source {database}: {exc}") from exc


def _snapshot_digest(sources: Sequence[dict[str, Any]]) -> str:
    return m1.content_hash({
        "version": MEMORY_VERSION,
        "sources": [{key: value for key, value in source.items() if key != "journal"} for source in sources],
    })


def freeze_memory_snapshot(path: Path, sources: Sequence[Path]) -> dict[str, Any]:
    """Pin explicitly selected model-arm journals, in oldest-to-newest order."""
    if not sources:
        raise ValueError("a memory snapshot needs at least one source arm")
    pinned = []
    for directory in sources:
        database = directory.resolve() / "events.sqlite3"
        prefix, _, _ = _read_source(database)
        if any(entry["journal_id"] == prefix["journal_id"] for entry in pinned):
            raise ValueError("memory snapshot includes the same journal more than once")
        pinned.append({"journal": str(database), **prefix})
    manifest = {"version": MEMORY_VERSION, "snapshot_sha256": _snapshot_digest(pinned), "sources": pinned}
    with path.open("xb") as target:
        target.write(m1.canonical_json_bytes(manifest))
    return manifest


def load_memory_snapshot(
    path: Path, *, output: Path, identity: dict[str, Any],
    receipt_index: dict[str, ArchivedEvaluation] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    sources = manifest.get("sources") if isinstance(manifest, dict) else None
    if (
        not isinstance(sources, list) or not sources
        or any(
            not isinstance(source, dict)
            or set(source) != {"journal", "through_sequence", "journal_id", "prefix_sha256"}
            or not isinstance(source["journal"], str)
            or type(source["through_sequence"]) is not int or source["through_sequence"] < 2
            for source in sources
        )
        or manifest.get("version") != MEMORY_VERSION
        or manifest.get("snapshot_sha256") != _snapshot_digest(sources)
        or not all(isinstance(source["journal_id"], str) for source in sources)
        or len({source["journal_id"] for source in sources}) != len(sources)
    ):
        raise m1.CampaignBlocked("invalid memory snapshot manifest")
    records = []
    scope = _scope(identity)
    runtime = identity.get("python_version"), identity.get("pandas_version")
    compatible_receipts = {}
    conflicts = set()
    for source in sources:
        database = (path.parent / source["journal"]).resolve()
        if database == output or database.is_relative_to(output):
            raise m1.CampaignBlocked("memory snapshot cannot include an active study arm")
        prefix, rows, source_runtime = _read_source(database, through=source["through_sequence"], expected_scope=scope)
        if any(source[key] != value for key, value in prefix.items()):
            raise m1.CampaignBlocked(f"memory source prefix changed for {database}")
        records.extend(rows)
        if receipt_index is not None and source_runtime == runtime and all(runtime):
            for row in rows:
                receipts = row["receipts"]
                if receipts.keys() != SCENARIOS.keys() or any(r["status"] != "complete" for r in receipts.values()):
                    continue
                digest = row["policy_hash"]
                previous = compatible_receipts.get(digest)
                if previous is not None and any(
                    receipts[scenario]["receipt_sha256"] != previous.receipts[scenario]["receipt_sha256"]
                    for scenario in SCENARIOS
                ):
                    conflicts.add(digest)
                compatible_receipts[digest] = ArchivedEvaluation(database, source["journal_id"], digest, receipts)
    if receipt_index is not None:
        receipt_index.update({key: value for key, value in compatible_receipts.items() if key not in conflicts})
    return manifest["snapshot_sha256"], records


def read_archived_receipts(evaluation: ArchivedEvaluation) -> dict[str, dict[str, Any]]:
    """Load only the matched pair of full results and verify their pinned hashes."""
    receipts = {}
    try:
        with closing(sqlite3.connect(evaluation.database.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("BEGIN")
            for scenario, source in evaluation.receipts.items():
                row = connection.execute(
                    "SELECT payload_json FROM events WHERE sequence=? "
                    "AND event_type IN ('policy_evaluated', 'policy_evaluation_reused')", (source["sequence"],),
                ).fetchone()
                payload = json.loads(row[0]) if row else {}
                if (
                    payload.get("event_id") != source["receipt_id"]
                    or payload.get("policy_hash") != evaluation.policy_hash
                    or m1.content_hash(payload.get("result")) != source["receipt_sha256"]
                ):
                    raise ValueError(f"source receipt changed for {source['receipt_id']}")
                receipts[scenario] = payload["result"]
    except (ValueError, sqlite3.Error) as exc:
        raise m1.CampaignBlocked(f"cannot reuse evaluation from {evaluation.database}: {exc}") from exc
    return receipts


def build_memory_index(connection: sqlite3.Connection, archived: Iterable[dict[str, Any]]) -> None:
    """Materialize an index with no dependency on a cache outside the pinned journals."""
    connection.execute(
        "CREATE TABLE evidence (id TEXT PRIMARY KEY, local INTEGER, ordinal INTEGER,"
        " candidate TEXT, field TEXT, metric TEXT, measured INTEGER, negative INTEGER, projection TEXT)"
    )
    _index_records(connection, archived, local=False)


def _index_records(connection: sqlite3.Connection, records: Iterable[dict[str, Any]], *, local: bool) -> None:
    connection.executemany(
        "INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            (
                item["evidence_id"], int(local), ordinal, item["policy_hash"],
                next(iter(item["changes"] or {}), None), (item["prediction"] or {}).get("metric"),
                int(bool(item["receipts"])), int(item["finding"] in NEGATIVE_FINDINGS),
                m1.canonical_json_bytes(item).decode(),
            )
            for ordinal, item in enumerate(records)
        ),
    )


def retrieve_memory(
    connection: sqlite3.Connection, *, database: Path, slot: int, previous: dict[str, Any] | None,
    previous_change: str | None, recent: bool,
) -> tuple[int, list[dict[str, Any]]]:
    # The archive is shared read-only across paired arms. The only mutable view
    # is rebuilt from this arm's strictly earlier prefix before every query.
    local = _read_source(database, before_slot=slot - 1)[1] if slot > 2 else []
    with connection:
        connection.execute("DELETE FROM evidence WHERE local=1")
        _index_records(connection, local, local=True)
        eligible, = connection.execute("SELECT count(*) FROM evidence").fetchone()
        ranking = "" if recent else (
            "coalesce(candidate = ?, 0) DESC, coalesce(field = ?, 0) DESC, "
            "coalesce(metric = ?, 0) DESC, measured DESC, negative DESC, "
        )
        query = (
            (previous or {}).get("parent_policy_hash"),
            previous_change,
            ((previous or {}).get("prediction") or {}).get("metric"),
        )
        rows = connection.execute(
            "SELECT local, projection FROM evidence ORDER BY " + ranking
            + "local DESC, ordinal DESC, id ASC LIMIT ?",
            (*(() if recent else query), MAX_CANDIDATES),
        ).fetchall()
    return eligible, [
        {**json.loads(projection), "origin": "current_session" if local else "prior_session"}
        for local, projection in rows
    ]
