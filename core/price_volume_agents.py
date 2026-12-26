"""Bounded recursive research controller for the M1 price/volume laboratory."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import time
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterator

from core.price_volume_model import _openrouter_key, budget_reservation, invoke_openrouter, invoke_responses
from core.price_volume_research import (
    BASE_COST_SCENARIO,
    STRESS_COST_SCENARIO,
    PolicySpec,
    aggregate_research_score,
    evaluate_policy,
    load_existing_data,
    research_prefix_digest,
    research_utility,
    retrospective_universe,
)


MAX_REQUEST_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 8 * 1024
MAX_WORKER_SECONDS = 180
NORMAL_DISPATCH_BUDGET = 27
HARD_DISPATCH_LIMIT = 30
AGENT_CONTENT_BYTES = 6_000
HYPOTHESIS_RATIONALE_CHARACTERS = 1_000
REVISION_RATIONALE_CHARACTERS = 2_000
MODEL_ID = "gpt-6.1-terra"
REASONING_EFFORT = "xhigh"
PANEL_RANGES = {
    "development": ("2021-01-04", "2022-12-30"),
    "selection": ("2023-01-03", "2024-12-31"),
    "audit": ("2025-01-02", "2025-12-31"),
}
DISABLED_FEATURES = (
    "shell_tool",
    "plugins",
    "apps",
    "multi_agent",
    "memories",
    "view_image",
)
ALLOWED_WORKER_EVENTS = {
    "thread.started",
    "turn.started",
    "turn.completed",
    "item.started",
    "item.completed",
}

A0_INSTRUCTION = (
    "Use the supplied observations and measured experiment history to propose a falsifiable price/volume "
    "experiment. Cite the supplied evidence and state your prediction before evaluation. Distinguish invalid "
    "experiments, insufficient evidence and measured policy outcomes. Respect the fixed schema, execution rules "
    "and budgets. When asked to revise your research process, use your measured failures to propose better "
    "instructions and concise research notes; do not alter evaluation or fabricate outcomes."
)

BASELINE_AGENT: dict[str, Any] = {
    "instruction": A0_INSTRUCTION,
    "research_notes": "",
    "parent_agent_hash": None,
    "evidence_ids": [],
    "rationale": "Frozen researcher reference A0.",
}

STRATEGY_GRAMMAR = {
    "breakout_sessions": (10, 20, 30, 40, 50, 60),
    "volume_multiplier": (1, 1.25, 1.5, 1.75, 2),
    "exit_sessions": (5, 10, 20),
}
ENTRY_GRAMMAR = {**STRATEGY_GRAMMAR, "entry_rule": ("breakout", "ema_cross")}
ENTRY_PROPOSAL_CONTRACT = "price-volume-entry/v1"
ENTRY_CONTRACT = "grounded-price-volume-entry/v1"
ENTRY_RULE_GUIDANCE = (
    "Policy settings without entry_rule use breakout: close above the prior window high. "
    "ema_cross replaces that condition with a close crossing from at or below its EMA to above it. "
    "The EMA span is breakout_sessions, seeded from the oldest of 200 eligible closes. "
    "Both rules use breakout_sessions for the prior-volume window and keep the same volume gate, "
    "market regime, ranking, exit and next-open execution. Changing only entry_rule isolates the mechanism."
)
HYPOTHESIS_METRICS = {
    "cagr": ("candidate_cagr", "reference_cagr"),
    "max_drawdown": ("candidate_max_drawdown", "reference_max_drawdown"),
    "closed_trades": ("candidate_closed_trade_count", "reference_closed_trade_count"),
}
HYPOTHESIS_CONTRACT = {
    "test": "The signed candidate-minus-parent change must meet minimum_effect in both cost scenarios.",
    "metrics": list(HYPOTHESIS_METRICS),
    "directions": ["increase", "decrease"],
    "feedback": "When sequential_feedback is supplied, cite its evidence_id, echo its hypothesis_outcome "
                "verdict, and explain how its result motivates a different controlled change.",
}

PROPOSAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["parent_policy_hash", "context_sha256", "changes", "evidence_ids", "prediction"],
    "properties": {
        "parent_policy_hash": {"type": "string"},
        "context_sha256": {"type": "string"},
        "changes": {"anyOf": [
            {
                "type": "object",
                "additionalProperties": False,
                "required": [field],
                "properties": {field: {"type": "number" if field == "volume_multiplier" else "integer",
                                       "enum": values}},
            }
            for field, values in STRATEGY_GRAMMAR.items()
        ]},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "prediction": {
            "type": "object",
            "additionalProperties": False,
            "required": ["rationale", "metric", "direction", "minimum_effect", "prior_verdict"],
            "properties": {
                "rationale": {"type": "string"},
                "metric": {"type": "string", "enum": list(HYPOTHESIS_METRICS)},
                "direction": {"type": "string", "enum": ["increase", "decrease"]},
                "minimum_effect": {"type": "number"},
                "prior_verdict": {"type": ["string", "null"], "enum": [None, "supported", "rejected", "inconclusive"]},
            },
        },
    },
}

EPISODE_PROPOSAL_SCHEMA: dict[str, Any] = {
    **PROPOSAL_SCHEMA,
    "required": [*PROPOSAL_SCHEMA["required"], "grounding"],
    "properties": {
        **PROPOSAL_SCHEMA["properties"],
        "grounding": {
            "type": "object", "additionalProperties": False,
            "required": ["predicted_parent_policy_hash", "predicted_changes", "prior_tested_field"],
            "properties": {
                "predicted_parent_policy_hash": {"type": "string"},
                "predicted_changes": PROPOSAL_SCHEMA["properties"]["changes"],
                "prior_tested_field": {"type": ["string", "null"], "enum": [None, *STRATEGY_GRAMMAR]},
            },
        },
    },
}

EPISODE_ATTRIBUTION_SCHEMA = deepcopy(EPISODE_PROPOSAL_SCHEMA)
_attribution = EPISODE_ATTRIBUTION_SCHEMA["properties"]["grounding"]
_attribution["required"].append("prior_metric_source_evidence_id")
_attribution["properties"]["prior_metric_source_evidence_id"] = {"type": ["string", "null"]}

_entry_change_schema = {
    "type": "object", "additionalProperties": False, "required": ["entry_rule"],
    "properties": {"entry_rule": {"type": "string", "enum": ENTRY_GRAMMAR["entry_rule"]}},
}
ENTRY_PROPOSAL_SCHEMA = deepcopy(PROPOSAL_SCHEMA)
ENTRY_PROPOSAL_SCHEMA["properties"]["changes"]["anyOf"].append(_entry_change_schema)

EPISODE_ENTRY_SCHEMA = deepcopy(EPISODE_ATTRIBUTION_SCHEMA)
_entry_properties = EPISODE_ENTRY_SCHEMA["properties"]
_entry_properties["changes"]["anyOf"].append(_entry_change_schema)
_entry_properties["grounding"]["properties"]["prior_tested_field"]["enum"].append("entry_rule")

REVISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["instruction", "research_notes", "parent_agent_hash", "evidence_ids", "rationale"],
    "properties": {
        "instruction": {"type": "string"},
        "research_notes": {"type": "string"},
        "parent_agent_hash": {"type": "string"},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "rationale": {"type": "string"},
    },
}


class CampaignError(RuntimeError):
    """The campaign cannot continue without violating its fixed contract."""


class CampaignBlocked(CampaignError):
    """A preflight or evidence requirement blocks campaign execution."""


class UncertainDispatch(CampaignError):
    """A durable intent exists without a settled worker result."""


class InvalidWorkerOutput(ValueError):
    """A worker response failed local schema or lineage validation."""


def canonical_json_bytes(value: object) -> bytes:
    """Canonical UTF-8 JSON plus the required single final newline."""
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        + "\n"
    ).encode("utf-8")


def content_hash(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def policy_primitive(policy: PolicySpec) -> dict[str, object]:
    return policy.settings()


def policy_hash(policy: PolicySpec) -> str:
    return content_hash(policy_primitive(policy))


def agent_hash(agent: dict[str, Any]) -> str:
    return content_hash(agent)


def validate_strategy_proposal(
    value: object,
    *,
    context: dict[str, Any],
    parent_policy: PolicySpec | None = None,
) -> PolicySpec:
    """Accept exactly one permitted policy-field change bound to this context."""
    required = {"parent_policy_hash", "context_sha256", "changes", "evidence_ids", "prediction"}
    if not isinstance(value, dict) or set(value) != required:
        raise InvalidWorkerOutput("proposal schema must contain the exact required keys")
    parent = parent_policy or PolicySpec()
    if value["parent_policy_hash"] != policy_hash(parent):
        raise InvalidWorkerOutput("proposal parent policy hash does not match its request")
    if value["context_sha256"] != context.get("context_sha256"):
        raise InvalidWorkerOutput("proposal context hash does not match its request")
    changes = value["changes"]
    if not isinstance(changes, dict) or len(changes) != 1:
        raise InvalidWorkerOutput("proposal must change exactly one strategy field")
    key, changed_value = next(iter(changes.items()))
    current = policy_primitive(parent)
    entry_contract = context.get("experiment_contract") in (ENTRY_CONTRACT, ENTRY_PROPOSAL_CONTRACT)
    grammar = ENTRY_GRAMMAR if entry_contract else STRATEGY_GRAMMAR
    value_types = {str} if key == "entry_rule" else {int, float}
    if (
        key not in grammar
        or type(changed_value) not in value_types
        or changed_value not in grammar[key]
    ):
        raise InvalidWorkerOutput("proposal value is outside the allowed strategy grammar")
    if changed_value == current.get(key, parent.entry_rule):
        raise InvalidWorkerOutput("proposal must change its selected policy field")
    evidence_ids = value["evidence_ids"]
    permitted_evidence = set(context.get("evidence_ids", ()))
    if (
        not isinstance(evidence_ids, list)
        or not evidence_ids
        or any(not isinstance(item, str) or not item for item in evidence_ids)
        or len(evidence_ids) != len(set(evidence_ids))
        or not set(evidence_ids) <= permitted_evidence
    ):
        raise InvalidWorkerOutput("proposal cites evidence not supplied in the request")
    prediction = value["prediction"]
    if "hypothesis_contract" in context:
        _validate_prediction(prediction, context.get("sequential_feedback"), evidence_ids)
    elif not isinstance(prediction, str) or not 1 <= len(prediction) <= 1000:
        raise InvalidWorkerOutput("proposal prediction must contain 1–1000 characters")
    values = dict(current)
    values[key] = changed_value
    try:
        return PolicySpec(**values)
    except (TypeError, ValueError) as exc:
        raise InvalidWorkerOutput("proposal could not be represented by the fixed policy") from exc


def _resolve_sequential_action(
    value: object, request: dict[str, Any], available: dict[str, PolicySpec],
) -> tuple[PolicySpec | None, PolicySpec | None, str]:
    """Resolve a submitted parent from the controller's allowlist before validating the edit."""
    parent_hash = value.get("parent_policy_hash") if isinstance(value, dict) else None
    parent = available.get(parent_hash) if isinstance(parent_hash, str) else None
    if parent is None:
        return None, None, "sequential proposal named an unavailable parent"
    try:
        return parent, validate_strategy_proposal(value, context=request, parent_policy=parent), "valid"
    except InvalidWorkerOutput as exc:
        return parent, None, str(exc)


def _validate_prediction(prediction: object, feedback: dict | None, evidence_ids: list[str]) -> None:
    required = {"rationale", "metric", "direction", "minimum_effect", "prior_verdict"}
    if not isinstance(prediction, dict) or set(prediction) != required:
        raise InvalidWorkerOutput("hypothesis must specify a rationale, metric, direction, effect and prior verdict")
    rationale, metric, direction, effect, prior_verdict = (
        prediction[key] for key in ("rationale", "metric", "direction", "minimum_effect", "prior_verdict")
    )
    if (
        not isinstance(rationale, str) or not 1 <= len(rationale.strip()) <= HYPOTHESIS_RATIONALE_CHARACTERS
        or not isinstance(metric, str) or metric not in HYPOTHESIS_METRICS
        or direction not in ("increase", "decrease")
        or type(effect) not in (int, float) or not 0 < effect <= 1000
        or (metric == "closed_trades" and not float(effect).is_integer())
        or (metric != "closed_trades" and effect > 1)
    ):
        raise InvalidWorkerOutput("hypothesis must precommit a valid metric, direction and positive threshold")
    if feedback is None:
        if prior_verdict is not None:
            raise InvalidWorkerOutput("the request has no prior experiment verdict")
    elif feedback["evidence_id"] not in evidence_ids or prior_verdict != feedback["hypothesis_outcome"]["verdict"]:
        raise InvalidWorkerOutput("follow-up must cite and acknowledge the measured prior hypothesis verdict")


def _hypothesis_outcome(response: dict[str, Any], utility: dict[str, Any]) -> dict[str, Any]:
    output = response.get("response")
    prediction = output.get("prediction") if isinstance(output, dict) else None
    if not isinstance(prediction, dict) or not utility.get("comparable") or "scenarios" not in utility:
        return {"verdict": "inconclusive", "signed_effects": {}}
    measured, reference = HYPOTHESIS_METRICS[prediction["metric"]]
    sign = 1 if prediction["direction"] == "increase" else -1
    effects = {
        scenario: sign * (values[measured] - values[reference])
        for scenario, values in utility["scenarios"].items()
    }
    passed = all(value >= prediction["minimum_effect"] - 1e-12 for value in effects.values())
    return {"verdict": "supported" if passed else "rejected", "signed_effects": effects}


def validate_agent_revision(
    value: object,
    *,
    parent: dict[str, Any],
    evidence_ids: frozenset[str],
) -> dict[str, Any]:
    """Validate a self-authored revision and bind it to the exact incumbent."""
    required = {"instruction", "research_notes", "parent_agent_hash", "evidence_ids", "rationale"}
    if not isinstance(value, dict) or set(value) != required:
        raise InvalidWorkerOutput("agent revision must contain the exact required keys")
    if value["parent_agent_hash"] != agent_hash(parent):
        raise InvalidWorkerOutput("revision parent does not match the incumbent agent")
    instruction = value["instruction"]
    notes = value["research_notes"]
    rationale = value["rationale"]
    if not isinstance(instruction, str) or not instruction.strip():
        raise InvalidWorkerOutput("revision instruction must be non-empty text")
    if not isinstance(notes, str):
        raise InvalidWorkerOutput("research_notes must be text")
    if len((instruction + notes).encode("utf-8")) > AGENT_CONTENT_BYTES:
        raise InvalidWorkerOutput("instruction plus research_notes exceed 6000 UTF-8 bytes")
    if not isinstance(rationale, str) or not rationale.strip() or len(rationale) > REVISION_RATIONALE_CHARACTERS:
        raise InvalidWorkerOutput("revision rationale exceeds the permitted length")
    cited = value["evidence_ids"]
    if (
        not isinstance(cited, list)
        or not cited
        or any(not isinstance(item, str) or not item for item in cited)
        or len(cited) != len(set(cited))
        or not set(cited) <= set(evidence_ids)
    ):
        raise InvalidWorkerOutput("revision may cite only supplied development evidence")
    if instruction == parent.get("instruction") and notes == parent.get("research_notes"):
        raise InvalidWorkerOutput("revision is a no-op")
    candidate = {
        "instruction": instruction,
        "research_notes": notes,
        "parent_agent_hash": agent_hash(parent),
        "evidence_ids": list(cited),
        "rationale": rationale,
    }
    canonical_json_bytes(candidate)
    return candidate


CONTINUOUS_CONTRACT = "price-volume-continuous/v1"
CONTINUOUS_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["action", "policy_hash", "context_sha256", "evidence_ids", "prediction"],
    "properties": {
        "action": {"type": "string", "enum": ["KEEP", "ADOPT", "ABSTAIN"]},
        "policy_hash": {"type": ["string", "null"]},
        "context_sha256": {"type": "string"},
        "evidence_ids": PROPOSAL_SCHEMA["properties"]["evidence_ids"],
        "prediction": PROPOSAL_SCHEMA["properties"]["prediction"],
    },
}


def _worker_schema_for_request(request: dict[str, Any]) -> dict[str, Any]:
    if request.get("experiment_contract") == CONTINUOUS_CONTRACT and request.get("phase") == "continuous_commit":
        return CONTINUOUS_DECISION_SCHEMA
    if request.get("phase") == "self_revision":
        return REVISION_SCHEMA
    if request.get("experiment_contract") == ENTRY_CONTRACT:
        return EPISODE_ENTRY_SCHEMA
    if request.get("experiment_contract") == ENTRY_PROPOSAL_CONTRACT:
        return ENTRY_PROPOSAL_SCHEMA
    if request.get("experiment_contract") == "grounded-price-volume/v2":
        return EPISODE_ATTRIBUTION_SCHEMA
    if request.get("experiment_contract") == "grounded-price-volume/v1":
        return EPISODE_PROPOSAL_SCHEMA
    return PROPOSAL_SCHEMA


def _minimal_worker_environment() -> dict[str, str]:
    """Pass only process essentials and the existing Codex home, never API keys."""
    allowed = (
        "PATH",
        "SystemRoot",
        "WINDIR",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "CODEX_HOME",
    )
    return {name: os.environ[name] for name in allowed if name in os.environ}


def build_codex_argv(
    *,
    executable: str,
    worker_dir: Path,
    schema_path: Path,
    model: str = MODEL_ID,
    reasoning_effort: str = REASONING_EFFORT,
) -> list[str]:
    """Construct the fixed non-interactive, ephemeral, read-only worker argv."""
    if model != MODEL_ID or reasoning_effort != REASONING_EFFORT:
        raise ValueError("M1 model and reasoning effort are immutable")
    command = [
        executable,
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--sandbox",
        "read-only",
        "--skip-git-repo-check",
        "--cd",
        str(Path(worker_dir).resolve()),
        "--model",
        model,
        "--output-schema",
        str(Path(schema_path).resolve()),
        "--json",
        "--color",
        "never",
        "-c",
        f'model_reasoning_effort="{reasoning_effort}"',
        "-c",
        'approval_policy="never"',
        "-c",
        'web_search="disabled"',
        "-c",
        "features.skill_mcp_dependency_install=false",
    ]
    for feature in DISABLED_FEATURES:
        command.extend(("--disable", feature))
    command.append("-")
    return command


def _terminate_owned_process_tree(process: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            check=False,
            timeout=10,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def codex_preflight(runtime: dict[str, Any]) -> dict[str, str]:
    """Check the existing CLI and required restriction flags without inference."""
    executable = str(runtime["codex_executable"])
    environment = _minimal_worker_environment()
    version = subprocess.run(
        [executable, "--version"], capture_output=True, text=True,
        timeout=15, shell=False, env=environment, check=True,
    ).stdout.strip()
    help_text = subprocess.run(
        [executable, "exec", "--help"], capture_output=True, text=True,
        timeout=15, shell=False, env=environment, check=True,
    ).stdout
    required_flags = ("--ephemeral", "--ignore-user-config", "--sandbox", "--output-schema", "--json", "--disable")
    missing = [flag for flag in required_flags if flag not in help_text]
    if missing:
        raise CampaignBlocked(f"installed Codex CLI is missing required restrictions/options: {', '.join(missing)}")
    login = subprocess.run(
        [executable, "login", "status"], capture_output=True, text=True,
        timeout=15, shell=False, env=environment, check=False,
    )
    if login.returncode != 0:
        raise CampaignBlocked("the existing Codex login is unavailable; authenticate before the campaign")
    return {"codex_version": version, "restrictions": "read-only; tools disabled; web disabled"}


def _parse_worker_jsonl(stdout: bytes) -> dict[str, Any]:
    if len(stdout) > 1024 * 1024:
        raise InvalidWorkerOutput("worker JSONL exceeded the bounded event output size")
    final_text: str | None = None
    usage: dict[str, int] | None = None
    usage_unknown = False
    unexpected: list[str] = []
    failure_events: list[dict[str, Any]] = []
    for raw_line in stdout.splitlines():
        if not raw_line.strip():
            continue
        try:
            event = json.loads(raw_line)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise InvalidWorkerOutput("worker emitted malformed JSONL") from exc
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise InvalidWorkerOutput("worker emitted an invalid JSONL event")
        event_type = event["type"]
        if event_type in {"turn.failed", "error"}:
            unexpected.append(event_type)
            usage_unknown = True
            if len(failure_events) < 4:
                failure_events.append({
                    "type": event_type,
                    "raw_event": raw_line[:8192].decode("utf-8", errors="ignore"),
                    "truncated": len(raw_line) > 8192,
                })
            continue
        if event_type not in ALLOWED_WORKER_EVENTS:
            unexpected.append(event_type)
            continue
        item = event.get("item")
        if isinstance(item, dict):
            item_type = item.get("type")
            if item_type not in {None, "agent_message", "reasoning"}:
                unexpected.append(f"item:{item_type}")
            if event_type == "item.completed" and item_type == "agent_message":
                text = item.get("text")
                if isinstance(text, str):
                    final_text = text
        if event_type == "turn.completed":
            candidate_usage = event.get("usage")
            if isinstance(candidate_usage, dict):
                raw_input = candidate_usage.get("input_tokens")
                raw_output = candidate_usage.get("output_tokens")
                raw_cached = candidate_usage.get("cached_input_tokens", 0)
                if (
                    type(raw_input) is int
                    and raw_input > 0
                    and type(raw_output) is int
                    and raw_output > 0
                    and type(raw_cached) is int
                    and 0 <= raw_cached <= raw_input
                ):
                    if not usage_unknown:
                        if usage is None:
                            usage = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
                        usage["input_tokens"] += raw_input
                        usage["cached_input_tokens"] += raw_cached
                        usage["output_tokens"] += raw_output
                else:
                    usage_unknown = True
            else:
                usage_unknown = True
    if usage_unknown:
        usage = None
    if unexpected:
        return {"status": "unexpected_event", "usage": usage, "unexpected_events": unexpected,
                "failure_events": failure_events}
    if final_text is None:
        return {"status": "missing_final_message", "usage": usage}
    if len(final_text.encode("utf-8")) > MAX_RESPONSE_BYTES:
        return {"status": "response_too_large", "usage": usage}
    try:
        response = json.loads(final_text)
    except json.JSONDecodeError:
        return {"status": "malformed_response", "usage": usage, "response_text": final_text}
    return {
        "status": "complete",
        "usage": usage,
        "response": response,
        "response_text": final_text,
    }


def invoke_codex(
    agent: dict[str, Any],
    request: dict[str, Any],
    *,
    runtime: dict[str, Any],
    worker_dir: Path,
) -> dict[str, Any]:
    """Invoke the existing Codex CLI once in a fresh read-only worker directory."""
    request_bytes = canonical_json_bytes({"agent": agent, "request": request})
    if len(request_bytes) > MAX_REQUEST_BYTES:
        raise ValueError("worker request exceeds 16 KiB")
    directory = Path(worker_dir).resolve()
    source_root = Path(runtime["source_root"]).resolve()
    if directory == source_root or source_root in directory.parents:
        raise ValueError("worker directory must be outside the source repository")
    if not directory.is_dir() or any(directory.iterdir()):
        raise ValueError("worker directory must exist and be empty")
    if runtime.get("model", MODEL_ID) != MODEL_ID or runtime.get("reasoning_effort", REASONING_EFFORT) != REASONING_EFFORT:
        raise ValueError("worker runtime model settings do not match frozen M1 settings")
    schema = _worker_schema_for_request(request)
    schema_path = directory / "response.schema.json"
    schema_path.write_bytes(canonical_json_bytes(schema))
    argv = build_codex_argv(
        executable=str(runtime["codex_executable"]),
        worker_dir=directory,
        schema_path=schema_path,
        model=runtime.get("model", MODEL_ID),
        reasoning_effort=runtime.get("reasoning_effort", REASONING_EFFORT),
    )
    timeout = min(MAX_WORKER_SECONDS, int(runtime.get("timeout_seconds", MAX_WORKER_SECONDS)))
    if timeout <= 0:
        raise ValueError("worker timeout must be positive")
    started = time.monotonic()
    process = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=directory,
        env=_minimal_worker_environment(),
        shell=False,
        text=False,
        start_new_session=os.name != "nt",
    )
    on_started = runtime.get("on_worker_started")
    if callable(on_started):
        on_started(process.pid)
    try:
        stdout, stderr = process.communicate(input=request_bytes, timeout=timeout)
    except subprocess.TimeoutExpired:
        _terminate_owned_process_tree(process)
        try:
            stdout, stderr = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
        return {
            "status": "timeout",
            "usage": None,
            "returncode": process.returncode,
            "stdout": stdout.decode("utf-8", errors="replace")[:1024 * 1024],
            "stderr": stderr.decode("utf-8", errors="replace")[:8192],
            "elapsed_seconds": time.monotonic() - started,
        }
    parsed = _parse_worker_jsonl(stdout)
    parsed["returncode"] = process.returncode
    parsed["stderr"] = stderr.decode("utf-8", errors="replace")[:8192]
    parsed["elapsed_seconds"] = time.monotonic() - started
    if process.returncode != 0 and parsed["status"] != "unexpected_event":
        parsed["status"] = "worker_failed"
    return parsed


def _canonical_payload(value: object) -> str:
    return canonical_json_bytes(value).decode("utf-8")


class CampaignJournal:
    """One append-only SQLite event table for a bounded campaign."""

    def __init__(self, campaign_dir: Path, *, create_identity: dict[str, Any] | None = None):
        self.directory = Path(campaign_dir).resolve()
        self.database = self.directory / "events.sqlite3"
        if create_identity is not None:
            unexpected = (
                [path for path in self.directory.iterdir() if path.name != ".campaign.lock"]
                if self.directory.exists()
                else []
            )
            if unexpected:
                raise CampaignError("campaign output directory must be new and empty")
            self.directory.mkdir(parents=True, exist_ok=True)
            self._create_schema()
            self.append("campaign_started", {"schema_version": 1, "identity": create_identity})
        elif not self.database.is_file():
            raise CampaignError("campaign event journal is missing")
        else:
            self._validate_schema()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10)
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _create_schema(self) -> None:
        with sqlite3.connect(self.database) as connection:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute(
                "CREATE TABLE events (sequence INTEGER PRIMARY KEY, event_type TEXT NOT NULL, payload_json TEXT NOT NULL)"
            )
            connection.executescript(
                "CREATE TRIGGER events_no_update BEFORE UPDATE ON events "
                "BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;"
                "CREATE TRIGGER events_no_delete BEFORE DELETE ON events "
                "BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;"
            )
            connection.commit()

    def _validate_schema(self) -> None:
        with self.connect() as connection:
            columns = connection.execute("PRAGMA table_info(events)").fetchall()
            if [(row[1], row[2]) for row in columns] != [
                ("sequence", "INTEGER"),
                ("event_type", "TEXT"),
                ("payload_json", "TEXT"),
            ]:
                raise CampaignError("event journal schema does not match version 1")
            events = self.read()
            if not events or events[0]["event_type"] != "campaign_started":
                raise CampaignError("campaign-start identity event is missing")
            if events[0]["payload"].get("schema_version") != 1:
                raise CampaignError("unsupported campaign event schema version")

    def append(self, event_type: str, payload: dict[str, Any]) -> int:
        if not isinstance(event_type, str) or not event_type:
            raise ValueError("event type must be non-empty text")
        payload_json = _canonical_payload(payload)
        with self.connect() as connection:
            cursor = connection.execute(
                "INSERT INTO events (event_type, payload_json) VALUES (?, ?)",
                (event_type, payload_json),
            )
            sequence = int(cursor.lastrowid)
            connection.commit()
        return sequence

    def read(self, event_type: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT sequence, event_type, payload_json FROM events"
        with self.connect() as connection:
            if event_type is None:
                rows = connection.execute(query + " ORDER BY sequence").fetchall()
            else:
                rows = connection.execute(query + " WHERE event_type = ? ORDER BY sequence", (event_type,)).fetchall()
        return [
            {"sequence": int(sequence), "event_type": event_type, "payload": json.loads(payload)}
            for sequence, event_type, payload in rows
        ]

    def find(self, event_type: str, field: str, value: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT sequence, payload_json FROM events "
                "WHERE event_type = ? AND json_extract(payload_json, ?) = ? ORDER BY sequence",
                (event_type, "$." + field, value),
            ).fetchall()
        return [
            {"sequence": sequence, "event_type": event_type, "payload": json.loads(payload)}
            for sequence, payload in rows
        ]


@contextmanager
def campaign_lock(campaign_dir: Path) -> Iterator[None]:
    """Hold one non-blocking output-local OS lock for a whole campaign run."""
    directory = Path(campaign_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / ".campaign.lock"
    with lock_path.open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt

                if stream.tell() == 0:
                    stream.write(b"0")
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise CampaignBlocked("another campaign writer holds the output lock") from exc
        yield


def _dispatch_count(journal: CampaignJournal) -> int:
    return len(journal.read("dispatch_intent"))


def _call_events(journal: CampaignJournal, call_id: str) -> tuple[dict[str, Any] | None, bool, dict[str, Any] | None]:
    reserved = False
    intent: dict[str, Any] | None = None
    settled = None
    for kind in ("reserved", "dispatch_intent", "worker_settled", "worker_failed"):
        matches = journal.find(kind, "call_id", call_id)
        if not matches:
            continue
        payload = matches[-1]["payload"]
        if kind == "reserved":
            reserved = True
        elif kind == "dispatch_intent":
            intent = payload
        else:
            settled = payload
    return settled, reserved, intent


def _require_metered_result(result: object, call_id: str) -> None:
    usage = result.get("usage") if isinstance(result, dict) else None
    if not isinstance(usage, dict) or any(
        type(usage.get(name)) is not int or usage[name] <= 0 for name in ("input_tokens", "output_tokens")
    ):
        raise CampaignBlocked(f"worker usage is unknown or invalid for {call_id}; further inference is blocked")
    cached = usage.get("cached_input_tokens", 0)
    if type(cached) is not int or not 0 <= cached <= usage["input_tokens"]:
        raise CampaignBlocked(f"worker cached usage is invalid for {call_id}; further inference is blocked")


def _dispatch_once(
    journal: CampaignJournal,
    *,
    call_id: str,
    agent: dict[str, Any],
    request: dict[str, Any],
    runtime: dict[str, Any],
    worker: Callable[..., dict[str, Any]],
    comparison_limit: int | None = None,
    before_dispatch: Callable[[], None] | None = None,
) -> dict[str, Any]:
    settled, reserved, intent = _call_events(journal, call_id)
    request_bytes = canonical_json_bytes(request)
    dispatch_payload = canonical_json_bytes({"agent": agent, "request": request})
    if len(dispatch_payload) > MAX_REQUEST_BYTES:
        raise CampaignBlocked("agent plus worker request exceeds the frozen 16 KiB limit")
    if settled is not None:
        if intent is None or intent.get("request_sha256") != hashlib.sha256(request_bytes).hexdigest():
            raise CampaignBlocked(f"settled dispatch {call_id} does not match its journaled request")
        if intent.get("agent_hash") != agent_hash(agent):
            raise CampaignBlocked(f"settled dispatch {call_id} does not match its journaled agent")
        if (
            intent.get("model") != runtime.get("model", MODEL_ID)
            or intent.get("reasoning_effort") != runtime.get("reasoning_effort", REASONING_EFFORT)
        ):
            raise CampaignBlocked(f"settled dispatch {call_id} does not match its journaled model settings")
        result = settled["result"]
        _require_metered_result(result, call_id)
        return result
    if intent:
        raise UncertainDispatch(f"dispatch {call_id} has no settled result; never redispatch automatically")
    if reserved:
        reservations = journal.find("reserved", "call_id", call_id)
        if reservations and reservations[-1]["payload"].get("request_sha256") != hashlib.sha256(request_bytes).hexdigest():
            raise CampaignBlocked(f"reservation {call_id} does not match its journaled request")
    approval = runtime.get("approval")
    prior_dispatches = (approval or {}).get("prior_dispatch_intents", 0)
    dispatch_count = _dispatch_count(journal)
    if comparison_limit is None:
        if prior_dispatches + dispatch_count >= NORMAL_DISPATCH_BUDGET:
            raise CampaignBlocked("the fixed 27-call campaign budget is exhausted")
        if dispatch_count >= HARD_DISPATCH_LIMIT:
            raise CampaignBlocked("30 durable dispatch intents reached")
    elif dispatch_count >= comparison_limit:
        raise CampaignBlocked("the reserved comparison arm dispatch limit is exhausted")
    try:
        budget = None if approval is None else budget_reservation(approval, dispatch_count)
    except CampaignBlocked as exc:
        _event_once(journal, "campaign_blocked", "model-budget", {
            "status": "blocked_model_budget", "reason": str(exc), "call_id": call_id,
        })
        raise
    if before_dispatch is not None:
        before_dispatch()
    if not reserved:
        journal.append("reserved", {"call_id": call_id, "request_sha256": hashlib.sha256(request_bytes).hexdigest()})
    # This transaction is durable before the worker process or callable begins.
    journal.append(
        "dispatch_intent",
        {
            "call_id": call_id,
            "request_sha256": hashlib.sha256(request_bytes).hexdigest(),
            "request": request,
            "agent": agent,
            "agent_hash": agent_hash(agent),
            "model": runtime.get("model", MODEL_ID),
            "reasoning_effort": runtime.get("reasoning_effort", REASONING_EFFORT),
            "budget_reservation": budget,
        },
    )
    worker_dir = None
    call_runtime = dict(runtime)
    call_runtime["on_worker_started"] = lambda pid: journal.append(
        "worker_started", {"call_id": call_id, "pid": int(pid)}
    )
    try:
        worker_dir = runtime["worker_dir_factory"]()
        result = worker(agent, request, runtime=call_runtime, worker_dir=worker_dir)
        if not isinstance(result, dict):
            raise TypeError("worker returned a non-object result")
    except Exception as exc:
        failure = {
            "status": "worker_failed",
            "usage": None,
            "error_type": type(exc).__name__,
            "error": str(exc)[:2000],
        }
        journal.append("worker_failed", {"call_id": call_id, "result": failure})
        raise CampaignBlocked(f"worker failed after dispatch intent for {call_id}; no retry: {type(exc).__name__}") from exc
    finally:
        if worker_dir is not None and runtime.get("cleanup_worker_dirs"):
            shutil.rmtree(worker_dir, ignore_errors=True)
    journal.append("worker_settled", {"call_id": call_id, "result": result})
    _require_metered_result(result, call_id)
    return result


def _event_once(
    journal: CampaignJournal,
    event_type: str,
    event_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    matches = journal.find(event_type, "event_id", event_id)
    if matches:
        return matches[0]["payload"]
    journal.append(event_type, {"event_id": event_id, **payload})
    return {"event_id": event_id, **payload}


def _usage_totals(results: list[dict[str, Any]]) -> dict[str, int]:
    totals = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    for result in results:
        usage = result.get("usage")
        if not isinstance(usage, dict):
            raise CampaignBlocked("unknown model usage blocks campaign progress")
        for name in totals:
            value = usage.get(name, 0)
            if type(value) is not int or value < 0:
                raise CampaignBlocked(f"invalid worker usage field: {name}")
            totals[name] += value
    return totals


def _panel_packet(
    *,
    panel_id: str,
    panel: tuple[str, str],
    data: dict[str, Any],
    p0_receipts: dict[str, dict[str, Any]],
    evidence_ids: list[str],
) -> dict[str, Any]:
    def compact_metrics(metrics: object) -> dict[str, Any] | None:
        if not isinstance(metrics, dict):
            return None
        keys = (
            "initial_equity", "final_equity", "total_return", "cagr", "max_drawdown",
            "closed_trade_count", "win_rate", "realized_pnl", "unrealized_pnl",
            "mean_exposure", "turnover", "friction_costs", "by_prior_close_spy_regime",
        )
        return {key: metrics.get(key) for key in keys}

    p0_summary = {
        scenario_id: {
            "status": receipt.get("status"),
            "metrics": compact_metrics(receipt.get("metrics")),
            "coverage_warnings": {
                key: (len(value) if isinstance(value, list) else value)
                for key, value in receipt.get("coverage_warnings", {}).items()
            },
        }
        for scenario_id, receipt in p0_receipts.items()
    }
    return {
        "panel_id": panel_id,
        "panel_start": panel[0],
        "panel_end": panel[1],
        "data_hashes": dict(data.get("input_hashes", {})),
        "p0_policy": policy_primitive(PolicySpec()),
        "p0_results": p0_summary,
        "allowed_changes": STRATEGY_GRAMMAR,
        "evidence_ids": list(evidence_ids),
    }


def _context(request: dict[str, Any]) -> dict[str, Any]:
    result = dict(request)
    result.pop("context_sha256", None)
    result["context_sha256"] = content_hash(result)
    return result


def _policy_receipts(
    journal: CampaignJournal,
    *,
    data: dict[str, Any],
    policy: PolicySpec,
    start: str,
    end: str,
    receipt_prefix: str,
    receipt_scope_sha256: str | None = None,
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    digest = policy_hash(policy)
    for scenario in (BASE_COST_SCENARIO, STRESS_COST_SCENARIO):
        event_id = f"{receipt_prefix}:{scenario.scenario_id}"
        evaluation_key = f"{start}:{end}:{digest}:{scenario.scenario_id}"
        if receipt_scope_sha256 is not None:
            evaluation_key = f"{receipt_scope_sha256}:{evaluation_key}"
        exact = journal.find("policy_evaluated", "event_id", event_id)
        matching = exact or journal.find("policy_evaluated", "evaluation_key", evaluation_key)
        if matching:
            previous = matching[0]["payload"]
            if previous.get("evaluation_key") != evaluation_key:
                raise CampaignBlocked(f"saved policy evaluation does not match {event_id}")
            existing = previous["result"]
            if receipt_scope_sha256 is not None and (
                previous.get("scope_sha256") != receipt_scope_sha256
                or previous.get("policy_hash") != digest
                or previous.get("result_sha256") != content_hash(existing)
            ):
                raise CampaignBlocked(f"saved receipt identity or digest changed for {event_id}")
            if not exact:
                _event_once(journal, "policy_evaluation_reused", event_id, {
                    "evaluation_key": evaluation_key, "source_event_id": previous["event_id"],
                })
        else:
            existing = evaluate_policy(data, policy, start=start, end=end, friction_scenario=scenario)
            binding = {} if receipt_scope_sha256 is None else {
                "scope_sha256": receipt_scope_sha256, "result_sha256": content_hash(existing),
            }
            _event_once(journal, "policy_evaluated", event_id, {
                "policy_hash": digest, "evaluation_key": evaluation_key, "result": existing, **binding,
            })
        results[scenario.scenario_id] = existing
    return results


def _research_call(
    journal: CampaignJournal,
    *,
    agent: dict[str, Any],
    request: dict[str, Any],
    call_id: str,
    runtime: dict[str, Any],
    worker: Callable[..., dict[str, Any]],
    parent_policy: PolicySpec,
    data: dict[str, Any],
    p0_evaluation: dict[str, dict[str, Any]],
    dispatch: Callable[..., dict[str, Any]] = _dispatch_once,
) -> dict[str, Any]:
    response = dispatch(
        journal,
        call_id=call_id,
        agent=agent,
        request=request,
        runtime=runtime,
        worker=worker,
    )
    valid = False
    policy = None
    reason = response.get("status", "unknown_worker_status")
    if response.get("status") == "complete" and isinstance(response.get("response"), dict):
        try:
            policy = validate_strategy_proposal(
                response["response"],
                context=request,
                parent_policy=parent_policy,
            )
            valid = True
            reason = "valid"
        except InvalidWorkerOutput as exc:
            reason = str(exc)
    evaluated = None
    utility = None
    if valid and policy is not None:
        policy_event_id = f"{call_id}:policy"
        policy_results = _policy_receipts(
            journal,
            data=data,
            policy=policy,
            start=request["panel_start"],
            end=request["panel_end"],
            receipt_prefix=policy_event_id,
        )
        evaluated = {"policy": policy_primitive(policy), "scenarios": policy_results}
        utility = research_utility(p0_evaluation, policy_results)
    else:
        # A metered malformed response remains visible and consumes its slot.
        if response.get("status") not in {"complete", "malformed_response", "response_too_large", "missing_final_message"}:
            raise CampaignBlocked(f"worker/runtime/tool failure blocks campaign progress: {reason}")
        utility = {
            "comparable": True,
            "utility": 0.0,
            "reason": "invalid_worker_output",
            "detail": reason,
        }
    return {
        "call_id": call_id,
        "agent_hash": agent_hash(agent),
        "used_evidence_ids": response["response"]["evidence_ids"] if valid else [],
        "valid": valid,
        "reason": reason,
        "policy": None if policy is None else policy_primitive(policy),
        "hypothesis_outcome": _hypothesis_outcome(response, utility),
        "prediction": response.get("response", {}).get("prediction") if isinstance(response.get("response"), dict) else None,
        "usage": response["usage"],
        "evaluation": evaluated,
        "utility": utility,
    }


def _p0_panels(
    journal: CampaignJournal, data: dict[str, Any], panel_ids: tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    receipts: dict[str, dict[str, Any]] = {}
    policy = PolicySpec()
    for panel_id in panel_ids:
        start, end = PANEL_RANGES[panel_id]
        receipts[panel_id] = _policy_receipts(
            journal,
            data=data,
            policy=policy,
            start=start,
            end=end,
            receipt_prefix=f"p0:{panel_id}",
        )
    return receipts


def _p0_is_complete(receipts: dict[str, dict[str, Any]]) -> bool:
    return all(
        scenario in receipts[panel_id]
        and receipts[panel_id][scenario].get("status") == "complete"
        and isinstance(receipts[panel_id][scenario].get("metrics"), dict)
        for panel_id in receipts
        for scenario in (BASE_COST_SCENARIO.scenario_id, STRESS_COST_SCENARIO.scenario_id)
    )


def _receipt_evidence_ids(panel_id: str) -> list[str]:
    return [f"p0:{panel_id}:{scenario}" for scenario in ("base", "stress")]


def _proposal_summary(proposal: dict[str, Any], index: int) -> dict[str, Any]:
    evaluation = proposal.get("evaluation")
    scenarios = {} if not isinstance(evaluation, dict) else evaluation.get("scenarios", {})
    metric_keys = (
        "total_return", "cagr", "max_drawdown", "closed_trade_count", "win_rate",
        "realized_pnl", "unrealized_pnl", "mean_exposure", "turnover", "friction_costs",
        "by_prior_close_spy_regime",
    )
    metrics = {
        scenario_id: {
            key: result["metrics"].get(key)
            for key in metric_keys
        }
        for scenario_id, result in scenarios.items()
        if isinstance(result, dict) and isinstance(result.get("metrics"), dict)
    }
    return {
        "evidence_id": proposal["evidence_id"],
        "proposal_index": index,
        "valid": proposal["valid"],
        "reason": proposal["reason"],
        "policy": proposal["policy"],
        "prediction": proposal["prediction"],
        "used_evidence_ids": proposal.get("used_evidence_ids", []),
        "hypothesis_outcome": proposal.get("hypothesis_outcome", {"verdict": "inconclusive"}),
        "utility": proposal["utility"],
        "scenario_metrics": metrics,
        "duplicate_of": proposal.get("duplicate_of"),
    }


def _agent_panel(
    journal: CampaignJournal,
    *,
    data: dict[str, Any],
    agent: dict[str, Any],
    panel_id: str,
    stage: str,
    generation: int,
    p0_receipts: dict[str, dict[str, Any]],
    runtime: dict[str, Any],
    worker: Callable[..., dict[str, Any]],
    blind_reference: dict[str, Any] | None = None,
) -> dict[str, Any]:
    start, end = PANEL_RANGES[panel_id]
    evidence_ids = _receipt_evidence_ids(panel_id) if blind_reference is None else blind_reference["evidence_ids"]
    packet = blind_reference if blind_reference is not None else _panel_packet(
        panel_id=panel_id,
        panel=(start, end),
        data=data,
        p0_receipts=p0_receipts,
        evidence_ids=evidence_ids,
    )
    proposals: list[dict[str, Any]] = []
    prior_by_policy: dict[str, int] = {}
    for slot in (1, 2):
        call_id = f"{stage}:g{generation}:{agent_hash(agent)}:{panel_id}:{slot}"
        request_fields: dict[str, Any] = {
            "phase": "research",
            "hypothesis_contract": HYPOTHESIS_CONTRACT,
            "panel_id": panel_id,
            "proposal_index": slot,
            "panel_start": start,
            "panel_end": end,
            "parent_policy_hash": policy_hash(PolicySpec()),
            "evidence_ids": evidence_ids,
            "evaluation_packet": packet,
        }
        request = _context(request_fields)
        proposal = _research_call(
            journal,
            agent=agent,
            request=request,
            call_id=call_id,
            runtime=runtime,
            worker=worker,
            parent_policy=PolicySpec(),
            data=data,
            p0_evaluation=p0_receipts[panel_id],
        )
        proposal["evidence_id"] = f"{stage}:g{generation}:{agent_hash(agent)}:{panel_id}:proposal:{slot}"
        digest = None if proposal["policy"] is None else content_hash(proposal["policy"])
        if digest is not None and digest in prior_by_policy:
            proposal["duplicate_of"] = prior_by_policy[digest]
        elif digest is not None:
            prior_by_policy[digest] = slot
            proposal["duplicate_of"] = None
        proposal["request_sha256"] = hashlib.sha256(canonical_json_bytes(request)).hexdigest()
        proposal_event_id = proposal["evidence_id"]
        _event_once(journal, "proposal_evaluated", proposal_event_id, {"receipt": proposal})
        proposals.append(proposal)

    score = aggregate_research_score([item["utility"] for item in proposals])
    usage = _usage_totals(proposals)
    return {
        "agent_hash": agent_hash(agent),
        "panel_id": panel_id,
        "proposals": proposals,
        "proposal_summaries": [_proposal_summary(item, index) for index, item in enumerate(proposals, 1)],
        "research_score": score,
        "all_valid": all(item["valid"] for item in proposals),
        "all_comparable": score["comparable"],
        "usage": usage,
    }


def decide_acceptance(incumbent: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Apply the frozen selection score, completeness, validity and token gate."""
    if not incumbent.get("all_valid") or not candidate.get("all_valid"):
        return {"decision": "retain", "reason": "invalid_proposal", "score_gain": None}
    if not incumbent.get("all_comparable") or not candidate.get("all_comparable"):
        return {"decision": "retain", "reason": "incomplete_or_incomparable_selection", "score_gain": None}
    incumbent_score = incumbent["research_score"].get("research_score")
    candidate_score = candidate["research_score"].get("research_score")
    if incumbent_score is None or candidate_score is None:
        return {"decision": "retain", "reason": "null_research_score", "score_gain": None}
    score_gain_decimal = Decimal(str(candidate_score)) - Decimal(str(incumbent_score))
    score_gain = float(score_gain_decimal)
    incumbent_usage = incumbent["usage"]
    candidate_usage = candidate["usage"]
    incumbent_tokens = incumbent_usage["input_tokens"] + incumbent_usage["output_tokens"]
    candidate_tokens = candidate_usage["input_tokens"] + candidate_usage["output_tokens"]
    token_gate = candidate_tokens <= 1.25 * incumbent_tokens
    passed = score_gain_decimal >= Decimal("0.0001") and token_gate
    return {
        "decision": "accepted" if passed else "retain",
        "reason": "gate_passed" if passed else (
            "insufficient_selection_gain" if score_gain_decimal < Decimal("0.0001") else "selection_token_budget_exceeded"
        ),
        "incumbent_research_score": float(incumbent_score),
        "candidate_research_score": float(candidate_score),
        "score_gain": score_gain,
        "incumbent_selection_tokens": incumbent_tokens,
        "candidate_selection_tokens": candidate_tokens,
        "candidate_cached_input_tokens": candidate_usage["cached_input_tokens"],
        "token_limit": 1.25 * incumbent_tokens,
    }


def _revision_call(
    journal: CampaignJournal,
    *,
    agent: dict[str, Any],
    generation: int,
    active_record: dict[str, Any],
    selection_verdict: dict[str, Any],
    runtime: dict[str, Any],
    worker: Callable[..., dict[str, Any]],
    dispatch: Callable[..., dict[str, Any]] = _dispatch_once,
    revision_task: str | None = None,
    fit_development: bool = False,
    artifact_byte_budget: int | None = None,
) -> dict[str, Any]:
    development = active_record["development"]
    by_panel = [list(record["proposal_summaries"]) for record in development]
    development_receipts = [summary for summaries in by_panel for summary in summaries]
    recent = [
        receipt for event in journal.read("proposal_evaluated")
        for receipt in [event["payload"]["receipt"]]
        if ":development:proposal:" in receipt["evidence_id"]
        and int(receipt["evidence_id"].split(":")[1][1:]) < generation
        and receipt["evidence_id"] not in {item["evidence_id"] for item in development_receipts}
    ][-3:]
    recent_summaries = [_proposal_summary(receipt, int(receipt["evidence_id"].rsplit(":", 1)[-1])) for receipt in recent]
    evidence_ids = [receipt["evidence_id"] for receipt in development_receipts + recent_summaries]
    fields = {
        "phase": "self_revision",
        "revision_task": revision_task or (
            "Identify a measured weakness in hypothesis generation, experiment design, or interpretation. "
            "Cite the development receipt that exposed it. Explain the instruction or method change and "
            "its expected effect under the fixed experiment and selection rules."
        ),
        "generation": generation,
        "parent_agent_hash": agent_hash(agent),
        "development_receipts": development_receipts,
        "recent_development_receipts": recent_summaries,
        "selection_verdict": dict(selection_verdict),
        "evidence_ids": evidence_ids,
    }
    if artifact_byte_budget is not None:
        fields["artifact_contract"] = {
            "max_serialized_utf8_bytes": artifact_byte_budget,
            "text_budget_guidance": (
                "This limit includes the JSON fields, lineage hash, evidence IDs and rationale. "
                "Keep instructions and notes compact, cite only the strongest evidence, and leave room for JSON encoding."
            ),
        }
    request = _context(fields)
    while recent_summaries and len(canonical_json_bytes({"agent": agent, "request": request})) > MAX_REQUEST_BYTES:
        evidence_ids.remove(recent_summaries.pop(0)["evidence_id"])
        request = _context(fields)
    if fit_development:
        omitted = 0
        while len(canonical_json_bytes({"agent": agent, "request": request})) > MAX_REQUEST_BYTES:
            longest = max(by_panel, key=len)
            if len(longest) <= 1:
                raise CampaignBlocked("required development evidence exceeds the revision request budget")
            removed = longest.pop(0)
            development_receipts.remove(removed)
            evidence_ids.remove(removed["evidence_id"])
            omitted += 1
            fields["omitted_development_receipts"] = omitted
            request = _context(fields)
    call_id = f"self_revision:g{generation}:{agent_hash(agent)}"
    response = dispatch(
        journal,
        call_id=call_id,
        agent=agent,
        request=request,
        runtime=runtime,
        worker=worker,
    )
    candidate = None
    reason = response.get("status", "unknown_worker_status")
    if response.get("status") == "complete" and isinstance(response.get("response"), dict):
        try:
            candidate = validate_agent_revision(
                response["response"],
                parent=agent,
                evidence_ids=frozenset(evidence_ids),
            )
            reason = "valid_revision"
        except InvalidWorkerOutput as exc:
            reason = str(exc)
    elif response.get("status") not in {
        "malformed_response", "response_too_large", "missing_final_message"
    }:
        raise CampaignBlocked(f"revision worker/runtime/tool failure blocks campaign: {reason}")
    revision = {
        "call_id": call_id,
        "parent_agent_hash": agent_hash(agent),
        "candidate_agent": candidate,
        "candidate_agent_hash": None if candidate is None else agent_hash(candidate),
        "valid": candidate is not None,
        "reason": reason,
        "usage": response["usage"],
        "request_sha256": hashlib.sha256(canonical_json_bytes(request)).hexdigest(),
    }
    _event_once(journal, "agent_revision", call_id, {"revision": revision})
    return revision


def _campaign_source_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    names = (
        "core/price_volume_research.py",
        "core/price_volume_agents.py",
        "core/price_volume_model.py",
        "core/backtest_fills.py",
        "price_volume_research.py",
    )
    return {name: file_hash(root / name) for name in names if (root / name).is_file()}


def _campaign_identity(data_root: Path, data: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "data_root": str(Path(data_root).resolve()),
        "input_hashes": dict(data.get("input_hashes", {})),
        "data_bundle_kind": data.get("metadata", {}).get("bundle_kind"),
        "retrospective_universe": retrospective_universe(data),
        "research_prefix_sha256": research_prefix_digest(data, PANEL_RANGES["selection"][1]),
        "source_hashes": _campaign_source_hashes(),
        "python_version": __import__("sys").version.split()[0],
        "pandas_version": __import__("pandas").__version__,
        "model": MODEL_ID,
        "reasoning_effort": REASONING_EFFORT,
        "a0": BASELINE_AGENT,
        "a0_hash": agent_hash(BASELINE_AGENT),
        "p0": policy_primitive(PolicySpec()),
        "panels": PANEL_RANGES,
        "normal_dispatch_budget": NORMAL_DISPATCH_BUDGET,
        "hard_dispatch_limit": HARD_DISPATCH_LIMIT,
    }


def _record_generation_decision(
    journal: CampaignJournal,
    *,
    generation: int,
    revision: dict[str, Any],
    decision: dict[str, Any],
    active_agent: dict[str, Any],
    candidate_agent: dict[str, Any] | None,
) -> dict[str, Any]:
    event_id = f"generation:{generation}:decision"
    payload = {
        "generation": generation,
        "revision_call_id": revision["call_id"],
        "revision_valid": revision["valid"],
        "revision_reason": revision["reason"],
        "candidate_agent_hash": None if candidate_agent is None else agent_hash(candidate_agent),
        "incumbent_agent_hash": agent_hash(active_agent),
        **decision,
    }
    _event_once(journal, "generation_decision", event_id, payload)
    return payload


def _sequential_proposal(
    journal: CampaignJournal,
    *,
    data: dict[str, Any],
    agent: dict[str, Any],
    arm: str,
    slot: int,
    previous: dict[str, Any] | None,
    p0_receipts: dict[str, dict[str, Any]],
    runtime: dict[str, Any],
    worker: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    start, end = PANEL_RANGES["development"]
    p0 = PolicySpec()
    available: dict[str, PolicySpec] = {policy_hash(p0): p0}
    if previous is not None and previous.get("policy") is not None:
        prior_values = previous["policy"]
        prior_policy = PolicySpec(**prior_values)
        available[policy_hash(prior_policy)] = prior_policy
    evidence_ids = _receipt_evidence_ids("development")
    feedback = None if previous is None else _proposal_summary(previous, 1)
    if feedback is not None:
        evidence_ids.append(feedback["evidence_id"])
    request = _context(
        {
            "phase": "sequential_research",
            "hypothesis_contract": HYPOTHESIS_CONTRACT,
            "proposal_index": slot,
            "panel_id": "development",
            "panel_start": start,
            "panel_end": end,
            "evaluation_packet": _panel_packet(
                panel_id="development",
                panel=(start, end),
                data=data,
                p0_receipts=p0_receipts["development"],
                evidence_ids=evidence_ids,
            ),
            "allowed_parent_policy_hashes": list(available),
            "evidence_ids": evidence_ids,
            "sequential_feedback": feedback,
        }
    )
    call_id = f"sequential:{arm}:{agent_hash(agent)}:{slot}"
    response = _dispatch_once(
        journal,
        call_id=call_id,
        agent=agent,
        request=request,
        runtime=runtime,
        worker=worker,
    )
    valid = False
    chosen = None
    policy = None
    reason = response.get("status", "unknown_worker_status")
    if response.get("status") == "complete" and isinstance(response.get("response"), dict):
        output = response["response"]
        chosen, policy, reason = _resolve_sequential_action(output, request, available)
        if policy is not None:
            if policy_hash(policy) in available:
                reason = "sequential proposal repeats an already measured policy"
            else:
                valid = True
    elif response.get("status") not in {"malformed_response", "response_too_large", "missing_final_message"}:
        raise CampaignBlocked(f"sequential worker/runtime/tool failure blocks campaign: {reason}")

    utility: dict[str, Any]
    evaluation = None
    if valid and policy is not None and chosen is not None:
        actual = _policy_receipts(
            journal,
            data=data,
            policy=policy,
            start=start,
            end=end,
            receipt_prefix=f"{call_id}:policy",
        )
        if policy_hash(chosen) == policy_hash(p0):
            parent_receipts = p0_receipts["development"]
        elif previous is not None and previous.get("evaluation") is not None:
            parent_receipts = previous["evaluation"]["scenarios"]
        else:  # pragma: no cover - parent map is built only from a valid previous policy
            raise CampaignError("sequential parent receipt is missing")
        utility = research_utility(parent_receipts, actual)
        evaluation = {"policy": policy_primitive(policy), "scenarios": actual}
    else:
        if response.get("status") not in {"complete", "malformed_response", "response_too_large", "missing_final_message"}:
            raise CampaignBlocked(f"sequential worker failure blocks campaign: {reason}")
        utility = {"comparable": True, "utility": 0.0, "reason": "invalid_worker_output", "detail": reason}

    receipt = {
        "call_id": call_id,
        "evidence_id": f"{call_id}:proposal",
        "agent_hash": agent_hash(agent),
        "valid": valid,
        "reason": reason,
        "parent_policy_hash": None if chosen is None else policy_hash(chosen),
        "used_evidence_ids": response["response"]["evidence_ids"] if valid else [],
        "policy": None if policy is None else policy_primitive(policy),
        "hypothesis_outcome": _hypothesis_outcome(response, utility),
        "prediction": response.get("response", {}).get("prediction") if isinstance(response.get("response"), dict) else None,
        "usage": response["usage"],
        "evaluation": evaluation,
        "utility": utility,
        "request_sha256": hashlib.sha256(canonical_json_bytes(request)).hexdigest(),
        "sequential_feedback_sha256": None if feedback is None else content_hash(feedback),
    }
    _event_once(journal, "sequential_proposal", call_id, {"receipt": receipt})
    return receipt


def _require_panel_input(data: dict[str, Any], *, panel_id: str, cutoff: str | None = None) -> None:
    end = cutoff if cutoff is not None else PANEL_RANGES[panel_id][1]
    metadata = data.get("metadata", {})
    if (
        str(metadata.get("data_cutoff")) != end
        or str(data["sessions"][-1]) != end
        or (data["bars"]["date"] > end).any()
        or (data["membership"]["effective_date"] > end).any()
        or (panel_id != "audit" and any(
            (row[key] or "") > end
            for row in data["identity_map"] for key in ("identity_asof", "admitted_start", "admitted_end")
        ))
    ):
        raise CampaignBlocked(f"{panel_id} input must contain only observations available through {end}")



def _campaign_runtime(source_root: Path, worker: Callable, runtime: dict | None) -> dict[str, Any]:
    settings = dict(runtime or {})
    if worker is invoke_codex:
        raise CampaignBlocked("Codex CLI cannot enforce the token and USD caps; an approved API worker is required")
    if worker in (invoke_responses, invoke_openrouter):
        approval = settings.get("approval")
        if not approval:
            raise CampaignBlocked("an explicit model campaign approval is required")
        settings["model"] = approval["model"]
        settings["reasoning_effort"] = "medium"
        if worker is invoke_openrouter:
            if approval.get("provider") != "openrouter":
                raise CampaignBlocked("the campaign requires the approved OpenRouter endpoint")
            _openrouter_key()
            settings["worker_kind"] = "openrouter"
            settings["sdk_version"] = __import__("httpx").__version__
        else:
            if not os.getenv("OPENAI_API_KEY"):
                raise CampaignBlocked("OPENAI_API_KEY is unavailable for the approved campaign")
            settings["worker_kind"] = "openai_responses"
            settings["sdk_version"] = __import__("openai").__version__
    else:
        settings.setdefault("model", MODEL_ID)
        settings.setdefault("reasoning_effort", REASONING_EFFORT)
        if settings["model"] != MODEL_ID or settings["reasoning_effort"] != REASONING_EFFORT:
            raise CampaignBlocked("scripted campaign model and reasoning settings changed")
        settings["worker_kind"] = "scripted_worker"
    settings.setdefault("source_root", str(source_root))
    settings.setdefault("worker_dir_factory", lambda: Path(tempfile.mkdtemp(prefix="codex-m1-worker-")))
    settings.setdefault("cleanup_worker_dirs", True)
    return settings


def _runtime_identity(runtime: dict) -> dict[str, Any]:
    return {
        "model": runtime["model"],
        "reasoning_effort": runtime["reasoning_effort"],
        "codex_executable": str(runtime.get("codex_executable", "injected-worker")),
        "worker_kind": runtime["worker_kind"],
        "model_approval": runtime.get("approval"),
        "sdk_version": runtime.get("sdk_version"),
    }


def run_campaign(
    campaign_dir: Path,
    *,
    data_root: Path,
    worker: Callable[..., dict[str, Any]] = invoke_codex,
    runtime: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run or resume optimization using only the pre-audit bundle."""
    resolved_data_root = Path(data_root).resolve()
    data = load_existing_data(resolved_data_root)
    _require_panel_input(data, panel_id="selection")
    source_root = Path(__file__).resolve().parents[1]
    actual_runtime = _campaign_runtime(source_root, worker, runtime)
    identity = json.loads(canonical_json_bytes(_campaign_identity(resolved_data_root, data)))
    identity.update(_runtime_identity(actual_runtime))

    with campaign_lock(Path(campaign_dir)):
        journal_path = Path(campaign_dir).resolve() / "events.sqlite3"
        if journal_path.exists():
            journal = CampaignJournal(Path(campaign_dir))
            started = journal.read()[0]["payload"]["identity"]
            if started != identity:
                raise CampaignBlocked("campaign source, data, A0, P0 or runtime identity changed")
        else:
            journal = CampaignJournal(Path(campaign_dir), create_identity=identity)

        if journal.read("agent_frozen"):
            report = campaign_report(Path(campaign_dir))
            _write_campaign_report(Path(campaign_dir), report)
            return report

        p0_receipts = _p0_panels(journal, data, ("development", "selection"))
        if not _p0_is_complete(p0_receipts):
            incomplete = [
                {
                    "panel_id": panel_id,
                    "scenario_id": scenario_id,
                    "status": result.get("status"),
                    "incomplete_date": result.get("incomplete_date"),
                    "incomplete_reason": result.get("incomplete_reason"),
                    "missing_observation": result.get("missing_observation"),
                    "last_valuation_date": result.get("last_valuation_date"),
                }
                for panel_id, scenario_receipts in p0_receipts.items()
                for scenario_id, result in scenario_receipts.items()
                if result.get("status") != "complete"
            ]
            _event_once(
                journal,
                "campaign_blocked",
                "p0-incomplete",
                {"status": "blocked_incomplete_p0", "incomplete_receipts": incomplete},
            )
            report = campaign_report(Path(campaign_dir))
            _write_campaign_report(Path(campaign_dir), report)
            return report

        development = _agent_panel(
            journal,
            data=data,
            agent=BASELINE_AGENT,
            panel_id="development",
            stage="baseline",
            generation=0,
            p0_receipts=p0_receipts,
            runtime=actual_runtime,
            worker=worker,
        )
        selection = _agent_panel(
            journal,
            data=data,
            agent=BASELINE_AGENT,
            panel_id="selection",
            stage="baseline",
            generation=0,
            p0_receipts=p0_receipts,
            runtime=actual_runtime,
            worker=worker,
        )
        if not selection["all_comparable"]:
            _event_once(
                journal,
                "campaign_blocked",
                "a0-selection-incomplete",
                {
                    "status": "blocked_incomplete_a0_selection",
                    "agent_hash": agent_hash(BASELINE_AGENT),
                    "research_score": selection["research_score"],
                    "incomparable_proposals": [
                        {"call_id": item["call_id"], "reason": item["utility"].get("reason")}
                        for item in selection["proposals"]
                        if not item["utility"].get("comparable")
                    ],
                },
            )
            report = campaign_report(Path(campaign_dir))
            _write_campaign_report(Path(campaign_dir), report)
            return report
        active_agent = BASELINE_AGENT
        active_record = {"development": [development], "selection": selection}
        active_verdict: dict[str, Any] = {"decision": "reference_A0", "generation": None}
        verdicts = {agent_hash(BASELINE_AGENT): active_verdict}

        generations = (actual_runtime.get("approval") or {}).get("revision_generations", 3)
        for generation in range(1, generations + 1):
            revision = _revision_call(
                journal,
                agent=active_agent,
                generation=generation,
                active_record=active_record,
                selection_verdict=verdicts[agent_hash(active_agent)],
                runtime=actual_runtime,
                worker=worker,
            )
            candidate_agent = revision["candidate_agent"]
            if candidate_agent is None:
                decision = {
                    "decision": "retain",
                    "reason": f"invalid_revision:{revision['reason']}",
                    "skipped_undispatched_proposals": 4,
                }
                event = _record_generation_decision(
                    journal,
                    generation=generation,
                    revision=revision,
                    decision=decision,
                    active_agent=active_agent,
                    candidate_agent=None,
                )
                verdicts[agent_hash(active_agent)] = {
                    "decision": event["decision"],
                    "generation": generation,
                }
                continue

            candidate_development = _agent_panel(
                journal,
                data=data,
                agent=candidate_agent,
                panel_id="development",
                stage="candidate",
                generation=generation,
                p0_receipts=p0_receipts,
                runtime=actual_runtime,
                worker=worker,
            )
            candidate_selection = _agent_panel(
                journal,
                data=data,
                agent=candidate_agent,
                panel_id="selection",
                stage="candidate",
                generation=generation,
                p0_receipts=p0_receipts,
                runtime=actual_runtime,
                worker=worker,
            )
            candidate_record = {
                "development": [candidate_development],
                "selection": candidate_selection,
            }
            decision = decide_acceptance(active_record["selection"], candidate_selection)
            event = _record_generation_decision(
                journal,
                generation=generation,
                revision=revision,
                decision=decision,
                active_agent=active_agent,
                candidate_agent=candidate_agent,
            )
            verdicts[agent_hash(active_agent)] = {
                "decision": "retained" if decision["decision"] != "accepted" else "superseded",
                "generation": generation,
            }
            if decision["decision"] == "accepted":
                active_agent = candidate_agent
                active_record = candidate_record
                verdicts[agent_hash(active_agent)] = {"decision": "accepted", "generation": generation}

        final_agent = active_agent
        for arm, arm_agent in (("A0", BASELINE_AGENT), ("final", final_agent)):
            first = _sequential_proposal(
                journal,
                data=data,
                agent=arm_agent,
                arm=arm,
                slot=1,
                previous=None,
                p0_receipts=p0_receipts,
                runtime=actual_runtime,
                worker=worker,
            )
            _sequential_proposal(
                journal,
                data=data,
                agent=arm_agent,
                arm=arm,
                slot=2,
                previous=first,
                p0_receipts=p0_receipts,
                runtime=actual_runtime,
                worker=worker,
            )

        _event_once(
            journal, "agent_frozen", "final-agent",
            {
                "agent": final_agent,
                "agent_hash": agent_hash(final_agent),
                "blind_reference": _panel_packet(
                    panel_id="development", panel=PANEL_RANGES["development"], data=data,
                    p0_receipts=p0_receipts["development"], evidence_ids=_receipt_evidence_ids("development"),
                ),
            },
        )
        report = campaign_report(Path(campaign_dir))
        _write_campaign_report(Path(campaign_dir), report)
        return report


def audit_campaign(
    campaign_dir: Path,
    *,
    audit_data_root: Path,
    worker: Callable[..., dict[str, Any]] = invoke_codex,
    runtime: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply the unchanged audit gate only after research and revision are frozen."""
    with campaign_lock(Path(campaign_dir)):
        journal = CampaignJournal(Path(campaign_dir))
        identity = journal.read("campaign_started")[0]["payload"]["identity"]
        frozen = journal.find("agent_frozen", "event_id", "final-agent")
        if not frozen:
            raise CampaignBlocked("freeze the research policy before accessing audit data")
        final_agent = frozen[0]["payload"]["agent"]
        final_agent_hash = frozen[0]["payload"]["agent_hash"]
        if final_agent_hash != agent_hash(final_agent):
            raise CampaignBlocked("frozen research policy identity changed")
        actual_runtime = _campaign_runtime(Path(__file__).resolve().parents[1], worker, runtime)
        if (
            identity.get("source_hashes") != _campaign_source_hashes()
            or identity.get("python_version") != __import__("sys").version.split()[0]
            or identity.get("pandas_version") != __import__("pandas").__version__
            or any(identity.get(key) != value for key, value in _runtime_identity(actual_runtime).items())
        ):
            raise CampaignBlocked("audit must use the frozen evaluator and worker settings")
        data_root = Path(audit_data_root).resolve()
        if data_root == Path(identity["data_root"]):
            raise CampaignBlocked("audit requires a separately supplied data root")
        data = load_existing_data(data_root)
        _require_panel_input(data, panel_id="audit")
        if research_prefix_digest(data, PANEL_RANGES["selection"][1]) != identity["research_prefix_sha256"]:
            raise CampaignBlocked("audit and optimization bundles disagree on pre-audit observations")
        if retrospective_universe(data) != identity["retrospective_universe"]:
            raise CampaignBlocked("audit and optimization bundle curation must match")
        audit_identity = {"data_root": str(data_root), "input_hashes": data["input_hashes"]}
        bound = _event_once(journal, "audit_started", "audit-input", audit_identity)
        if {key: bound[key] for key in audit_identity} != audit_identity:
            raise CampaignBlocked("audit data identity changed")
        if journal.read("campaign_finished"):
            report = campaign_report(Path(campaign_dir))
            _write_campaign_report(Path(campaign_dir), report)
            return report
        audit_receipts = _p0_panels(journal, data, ("audit",))
        if not _p0_is_complete(audit_receipts):
            _event_once(journal, "audit_decision", "final-audit", {
                "decision": "inconclusive", "reason": "incomplete_audit_reference", "score_gain": None,
            })
        else:
            audit_a0 = _agent_panel(
                journal,
                data=data,
                agent=BASELINE_AGENT,
                panel_id="audit",
                stage="audit_A0",
                generation=(actual_runtime.get("approval") or {}).get("revision_generations", 3),
                p0_receipts=audit_receipts,
                runtime=actual_runtime,
                worker=worker,
                blind_reference=frozen[0]["payload"]["blind_reference"],
            )
            audit_final = _agent_panel(
                journal,
                data=data,
                agent=final_agent,
                panel_id="audit",
                stage="audit_final",
                generation=(actual_runtime.get("approval") or {}).get("revision_generations", 3),
                p0_receipts=audit_receipts,
                runtime=actual_runtime,
                worker=worker,
                blind_reference=frozen[0]["payload"]["blind_reference"],
            )
            audit_decision = decide_acceptance(audit_a0, audit_final)
            if final_agent_hash == agent_hash(BASELINE_AGENT):
                audit_decision = {
                    **audit_decision,
                    "decision": "retain",
                    "reason": "final_agent_is_A0_repeated_sample_variation_only",
                }
            gate_passed = audit_decision["decision"] == "accepted"
            genuine_worker = worker in (invoke_responses, invoke_openrouter)
            audit_decision["agent_improvement_observed_on_audit"] = bool(
                genuine_worker and not identity["retrospective_universe"]
                and final_agent_hash != agent_hash(BASELINE_AGENT) and gate_passed
            )
            if not genuine_worker:
                audit_decision["scripted_gate_outcome"] = "accepted" if gate_passed else "retained"
            _event_once(journal, "audit_decision", "final-audit", audit_decision)


        _event_once(journal, "campaign_finished", "complete", {
            "status": "complete", "final_agent_hash": final_agent_hash,
            "dispatch_count": _dispatch_count(journal), "scripted_worker": worker not in (invoke_responses, invoke_openrouter),
        })
        report = campaign_report(Path(campaign_dir))
        _write_campaign_report(Path(campaign_dir), report)
        return report


def _partition_usage(calls: list[dict[str, Any]], *, audit: bool) -> dict[str, int] | None:
    selected = [call for call in calls if call["call_id"].startswith("audit_") == audit]
    return _usage_totals(selected) if all(call["usage_known"] for call in selected) else None


def campaign_report(campaign_dir: Path) -> dict[str, Any]:
    """Derive a compact status report from the append-only event journal."""
    journal = CampaignJournal(Path(campaign_dir))
    events = journal.read()
    identity = events[0]["payload"]["identity"]
    payloads = [(event["event_type"], event["payload"]) for event in events]
    finished = next((payload for kind, payload in payloads if kind == "campaign_finished"), None)
    blocked = next((payload for kind, payload in payloads if kind == "campaign_blocked"), None)
    settled = {
        payload.get("call_id"): payload.get("result", {})
        for kind, payload in payloads
        if kind in {"worker_settled", "worker_failed"}
    }
    intents = [payload for kind, payload in payloads if kind == "dispatch_intent"]
    calls = []
    total_usage = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    usage_complete = True
    total_elapsed = 0.0
    for intent in intents:
        result = settled.get(intent["call_id"])
        usage = result.get("usage") if isinstance(result, dict) else None
        usage_known = (
            isinstance(usage, dict)
            and all(type(usage.get(key)) is int and usage[key] > 0 for key in ("input_tokens", "output_tokens"))
            and type(usage.get("cached_input_tokens", 0)) is int
            and 0 <= usage.get("cached_input_tokens", 0) <= usage["input_tokens"]
        )
        if usage_known:
            for key in total_usage:
                total_usage[key] += int(usage.get(key, 0))
        else:
            usage_complete = False
        if isinstance(result, dict) and isinstance(result.get("elapsed_seconds"), (int, float)):
            total_elapsed += float(result["elapsed_seconds"])
        calls.append(
            {
                "call_id": intent["call_id"],
                "agent_hash": intent.get("agent_hash"),
                "model": intent.get("model"),
                "reasoning_effort": intent.get("reasoning_effort"),
                "request_sha256": intent.get("request_sha256"),
                "status": None if result is None else result.get("status"),
                "usage": usage,
                "provider_cost_usd": None if result is None else result.get("provider_cost_usd"),
                "budget_reservation": intent.get("budget_reservation"),
                "diagnostic": None if result is None else {
                    key: result[key] for key in (
                        "error_type", "http_status", "provider_code", "provider_status", "provider_reason",
                        "provider", "provider_response_id", "returncode", "unexpected_events", "failure_events",
                    ) if key in result
                },
                "usage_known": usage_known,
                "elapsed_seconds": None if result is None else result.get("elapsed_seconds"),
                "settled": result is not None,
            }
        )
    frozen = next((payload for kind, payload in payloads if kind == "agent_frozen"), None)
    final_hash = finished.get("final_agent_hash") if finished else (frozen or {}).get("agent_hash")
    final_usage = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    for intent in intents:
        if final_hash is None or intent.get("agent_hash") != final_hash:
            continue
        result = settled.get(intent["call_id"], {})
        usage = result.get("usage") if isinstance(result, dict) else None
        if isinstance(usage, dict) and all(
            type(usage.get(key, 0)) is int and usage.get(key, 0) >= 0 for key in final_usage
        ):
            for key in final_usage:
                final_usage[key] += int(usage.get(key, 0))

    p0 = {}
    for kind, payload in payloads:
        if kind != "policy_evaluated" or not str(payload.get("event_id", "")).startswith("p0:"):
            continue
        metrics = payload["result"].get("metrics")
        metric_keys = (
            "initial_equity", "final_equity", "total_return", "cagr", "max_drawdown",
            "closed_trade_count", "win_rate", "realized_pnl", "unrealized_pnl",
            "mean_exposure", "turnover", "friction_costs", "by_prior_close_spy_regime",
        )
        p0[payload["event_id"]] = {
            "status": payload["result"].get("status"),
            "start": payload["result"].get("start"),
            "end": payload["result"].get("end"),
            "incomplete_date": payload["result"].get("incomplete_date"),
            "incomplete_reason": payload["result"].get("incomplete_reason"),
            "missing_observation": payload["result"].get("missing_observation"),
            "last_valuation_date": payload["result"].get("last_valuation_date"),
            "metrics": None if not isinstance(metrics, dict) else {key: metrics.get(key) for key in metric_keys},
        }
    proposal_receipts = []
    for kind, payload in payloads:
        if kind != "proposal_evaluated":
            continue
        receipt = payload["receipt"]
        proposal_receipts.append(
            {
                **_proposal_summary(receipt, int(str(receipt["evidence_id"]).rsplit(":", 1)[-1])),
                "call_id": receipt.get("call_id"),
                "agent_hash": receipt.get("agent_hash"),
                "usage": receipt.get("usage"),
            }
        )
    decisions = [payload for kind, payload in payloads if kind == "generation_decision"]
    revisions = [payload["revision"] for kind, payload in payloads if kind == "agent_revision"]
    audit = next((payload for kind, payload in payloads if kind == "audit_decision"), None)
    sequential = []
    for kind, payload in payloads:
        if kind == "sequential_proposal":
            receipt = payload["receipt"]
            sequential.append(
                {
                    **_proposal_summary(receipt, int(receipt["call_id"].rsplit(":", 1)[-1])),
                    "call_id": receipt.get("call_id"),
                    "agent_hash": receipt.get("agent_hash"),
                    "parent_policy_hash": receipt.get("parent_policy_hash"),
                    "sequential_feedback_sha256": receipt.get("sequential_feedback_sha256"),
                    "usage": receipt.get("usage"),
                }
            )
    unsettled = [intent["call_id"] for intent in intents if intent["call_id"] not in settled]
    failed_calls = [
        call
        for call in calls
        if call["status"] in {"worker_failed", "timeout", "unexpected_event", "budget_violation", "input_limit"}
        or not call["usage_known"]
    ]
    if finished:
        status = "complete"
    elif blocked:
        status = blocked.get("status", "blocked")
    elif unsettled:
        status = "uncertain_dispatch"
        blocked = {"reason": "unsettled_dispatch_intents", "call_ids": unsettled}
    elif failed_calls:
        status = "blocked_worker"
        blocked = {"reason": "worker_or_usage_failure", "calls": failed_calls}
    elif frozen and not any(kind == "audit_started" for kind, _ in payloads):
        status = "awaiting_audit"
    else:
        status = "in_progress"
    runtime_preflight = next((payload for kind, payload in payloads if kind == "runtime_preflight"), None)
    genuine = bool(
        identity.get("worker_kind") in {"codex_cli", "openai_responses", "openrouter"}
        and any(
            call["settled"]
            and call["status"] in {"complete", "malformed_response", "response_too_large"}
            and isinstance(call["usage"], dict)
            for call in calls
        )
    )
    if genuine:
        evidence_origin = "genuine_model_inference"
    elif not intents:
        evidence_origin = "no_model_calls"
    elif identity.get("worker_kind") == "scripted_worker":
        evidence_origin = "scripted_worker"
    else:
        evidence_origin = "incomplete_inference"
    retrospective = (
        identity.get("retrospective_universe", False)
        or identity.get("data_bundle_kind") == "price_volume_complete_bar_subset_v1"
        or identity.get("input_hashes", {}).get("bundle_manifest.json")
        == "0444e4f64dcffe1e74d0d8c18ce4a36ad0edd905ca63370399071558f93c93dc"
    )
    universe_interpretation = (
        "Retrospectively filtered universe: ticker inclusion uses bar availability through the full period."
        if retrospective else None
    )
    reservations = [call["budget_reservation"] for call in calls if call["budget_reservation"] is not None]
    approval = identity.get("model_approval")
    budget_accounting = None
    if approval is not None:
        provider_costs = [Decimal(call["provider_cost_usd"]) for call in calls if call["provider_cost_usd"] is not None]
        budget_accounting = {
            "provider_metered_usd": str(sum(provider_costs, Decimal(0))) if len(provider_costs) == len(calls) else None,
            "provider_metered_subtotal_usd": str(sum(provider_costs, Decimal(0))) if provider_costs else None,
            "prior_dispatch_intents": approval.get("prior_dispatch_intents", 0),
            "revision_generations": approval.get("revision_generations", 3),
            "reserved_tokens": sum(item["input_tokens"] + item["output_tokens"] for item in reservations),
            "reserved_worker_seconds": sum(item["seconds"] for item in reservations),
            "reserved_usd": str(sum(Decimal(item["cost_upper_bound_usd"]) for item in reservations)),
            "uncached_quote_usage_usd": None if not usage_complete else str((
                total_usage["input_tokens"] * Decimal(approval["input_usd_per_million"])
                + total_usage["output_tokens"] * Decimal(approval["output_usd_per_million"])
            ) / 1_000_000),
        }
    preflight_panels = ("development", "selection") if identity.get("schema_version") == 2 else (
        "development", "selection", "audit", "full",
    )
    return {
        "schema_version": 1,
        "status": status,
        "budget_accounting": budget_accounting,
        "campaign_identity": identity,
        "input_hashes": identity.get("input_hashes", {}),
        "source_hashes": identity.get("source_hashes", {}),
        "p0_preflight": {
            "complete": all(
                p0.get(f"p0:{panel}:{scenario}", {}).get("status") == "complete"
                for panel in preflight_panels for scenario in ("base", "stress")
            ),
            "receipts": p0,
            "required_receipt_count": len(preflight_panels) * 2,
        },
        "dispatch_count": len(intents),
        "dispatch_limit": 12 + 5 * (approval or {}).get("revision_generations", 3),
        "hard_dispatch_ceiling": HARD_DISPATCH_LIMIT,
        "calls": calls,
        "campaign_usage": total_usage if usage_complete else None,
        "optimization_usage": (
            total_usage if usage_complete else None
        ) if identity.get("schema_version") != 2 else _partition_usage(calls, audit=False),
        "audit_usage": _partition_usage(calls, audit=True),
        "usage_complete": usage_complete,
        "recorded_usage_subtotal": total_usage,
        "universe_interpretation": universe_interpretation,
        "evidence_scope": (
            "retrospective_engineering" if retrospective else (
                "synthetic_engineering" if identity.get("worker_kind") == "scripted_worker" else "historical_development"
            )
        ),
        "optimization_elapsed_seconds": total_elapsed,
        "final_agent_hash": final_hash,
        "final_agent_marginal_usage": final_usage if finished and usage_complete else None,
        "generation_decisions": decisions,
        "agent_revisions": revisions,
        "proposal_receipts": proposal_receipts,
        "audit_decision": audit,
        "runtime_preflight": runtime_preflight,
        "sequential_proposals": sequential,
        "genuine_model_outputs": genuine,
        "evidence_origin": evidence_origin,
        "software_path_completed": bool(finished),
        "agent_improvement_observed_on_audit": (
            None if retrospective or audit is None or audit.get("score_gain") is None
            else bool(audit.get("agent_improvement_observed_on_audit")) if genuine else False
        ),
        "historical_strategy_gain": "not_established",
        "financial_optimization_improvement": "not_established",
        "economic_validity": "not_established",
        "promotion": "not_evaluated",
        "blocked_reason": None if blocked is None else blocked,
        "raw_evidence": "events.sqlite3",
    }


def _write_campaign_report(campaign_dir: Path, report: dict[str, Any]) -> None:
    directory = Path(campaign_dir)
    report_path = directory / "report.json"
    temporary = directory / ".report.json.tmp"
    temporary.write_bytes(canonical_json_bytes(report))
    os.replace(temporary, report_path)
    usage = report["optimization_usage"]
    audit_improvement = report["agent_improvement_observed_on_audit"]
    lines = [
        "# Recursive Agent Optimization M1 campaign",
        "",
        f"- Status: `{report['status']}`",
        f"- Genuine model outputs: `{str(report['genuine_model_outputs']).lower()}`",
        f"- Durable dispatches: {report['dispatch_count']} / {report['dispatch_limit']}",
        f"- Input tokens: {usage['input_tokens'] if usage is not None else 'unknown'}",
        f"- Cached input tokens: {usage['cached_input_tokens'] if usage is not None else 'unknown'}",
        f"- Output tokens: {usage['output_tokens'] if usage is not None else 'unknown'}",
        f"- Final agent hash: `{report['final_agent_hash'] or 'not established'}`",
        f"- Audit improvement observed: `{str(audit_improvement).lower() if audit_improvement is not None else 'not evaluated'}`",
        f"- P0 complete: `{str(report['p0_preflight']['complete']).lower()}`",
        "- Historical strategy gain/economic validity: not established",
        "",
        "See `events.sqlite3` for append-only requests, responses, receipts and usage.",
    ]
    if report.get("universe_interpretation"):
        lines.insert(2, f"- Universe: {report['universe_interpretation']}")
    if not report["usage_complete"]:
        lines.insert(3, f"- Recorded usage subtotal only: {report['recorded_usage_subtotal']}; total usage is unknown.")
    summary_path = directory / "report.md"
    summary_tmp = directory / ".report.md.tmp"
    summary_tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(summary_tmp, summary_path)
