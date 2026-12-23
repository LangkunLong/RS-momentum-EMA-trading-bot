"""Tool-free model transports for an explicitly approved M1 campaign."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import os
import re
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import monotonic
from typing import Any


def load_model_approval(path: Path, *, comparison: bool = False) -> dict[str, Any]:
    approval = json.loads(path.read_text(encoding="utf-8"))
    required = {
        "model", "input_tokens_per_call", "output_tokens_per_call", "total_tokens",
        "input_usd_per_million", "output_usd_per_million", "total_usd",
        "seconds_per_call", "total_worker_seconds",
    }
    openrouter = isinstance(approval, dict) and approval.get("provider") == "openrouter"
    if openrouter:
        required |= {"provider", "endpoint"}
    optional = {"prior_dispatch_intents", "revision_generations"}
    if openrouter:
        optional.add("model_snapshot")
    if not isinstance(approval, dict) or set(approval) - optional != required:
        raise ValueError("approval must name the model and all token, cost and execution limits")
    model = approval["model"]
    if openrouter:
        if (
            not isinstance(model, str) or not re.fullmatch(r"[a-z0-9.-]+/[a-z0-9.-]+", model)
            or not isinstance(approval["endpoint"], str)
            or not re.fullmatch(r"[a-z0-9-]+/[a-z0-9./-]+", approval["endpoint"])
        ):
            raise ValueError("OpenRouter approval must name a model and an exact provider endpoint")
        snapshot = approval.get("model_snapshot")
        if snapshot is not None and (
            not isinstance(snapshot, str)
            or not re.fullmatch(re.escape(model) + r"-[0-9]{8}", snapshot)
        ):
            raise ValueError("an OpenRouter model snapshot must pin the approved model and release date")
    elif not isinstance(model, str) or not re.fullmatch(r"[a-z0-9.\-]+-\d{4}-\d{2}-\d{2}", model):
        raise ValueError("approval must pin a dated API model snapshot")
    if any(
        type(approval[key]) is not int or approval[key] <= 0
        for key in ("input_tokens_per_call", "output_tokens_per_call", "total_tokens",
                    "seconds_per_call", "total_worker_seconds")
    ):
        raise ValueError("approval token and second limits must be positive integers")
    if approval["seconds_per_call"] > 180 or approval["output_tokens_per_call"] < 16:
        raise ValueError("use at most 180 seconds and at least 16 output tokens per call")
    prior = approval.get("prior_dispatch_intents", 0)
    generations = approval.get("revision_generations", 3)
    if type(prior) is not int or prior < 0 or type(generations) is not int or not 1 <= generations <= 3:
        raise ValueError("approval must have nonnegative prior intents and one to three revision generations")
    if not comparison and prior + (12 + 5 * generations) > 27:
        raise ValueError("the planned campaign does not fit within the 27 approved intents including prior runs")
    for key in ("input_usd_per_million", "output_usd_per_million", "total_usd"):
        if not isinstance(approval[key], str):
            raise ValueError("approval amounts must be decimal strings")
        try:
            amount = Decimal(approval[key])
        except InvalidOperation:
            raise ValueError("approval amounts must be finite positive decimals") from None
        if not amount.is_finite() or not 0 < amount <= 1_000_000 or amount.as_tuple().exponent < -9:
            raise ValueError("approval amounts must be positive decimals with at most nine fractional digits")
    return approval


def budget_reservation(approval: dict[str, Any], prior_calls: int) -> dict[str, Any]:
    from core.price_volume_agents import CampaignBlocked

    inputs = approval["input_tokens_per_call"]
    outputs = approval["output_tokens_per_call"]
    seconds = approval["seconds_per_call"]
    cost = (
        Decimal(approval["input_usd_per_million"]) * inputs
        + Decimal(approval["output_usd_per_million"]) * outputs
    ) / 1_000_000
    calls = approval.get("prior_dispatch_intents", 0) + prior_calls + 1
    if (
        calls * (inputs + outputs) > approval["total_tokens"]
        or calls * cost > Decimal(approval["total_usd"])
        or calls * seconds > approval["total_worker_seconds"]
    ):
        raise CampaignBlocked("approved worker token, cost or execution budget cannot reserve the next call")
    return {"input_tokens": inputs, "output_tokens": outputs, "cost_upper_bound_usd": str(cost), "seconds": seconds}



def _openrouter_key() -> str:
    primary = os.getenv("OPENROUTER_API_KEY")
    alternate = os.getenv("OPENROUTER")
    if primary and alternate and primary != alternate:
        raise ValueError("OPENROUTER_API_KEY and OPENROUTER identify different credentials")
    if not (primary or alternate):
        raise ValueError("an OpenRouter inference key is required")
    return primary or alternate


def _openrouter_route(endpoint_catalog: dict[str, Any], approval: dict[str, Any]) -> str:
    data = endpoint_catalog["data"]
    routes = [entry for entry in data["endpoints"] if entry.get("tag") == approval["endpoint"]]
    if data["id"] != approval["model"] or len(routes) != 1:
        raise ValueError("the approved model/provider route is unavailable")
    route = routes[0]
    pinned = approval.get("model_snapshot")
    if pinned is not None and route["name"].rsplit(" | ", 1)[-1] != pinned:
        raise ValueError("the approved OpenRouter route no longer serves the pinned model snapshot")
    supported = set(route.get("supported_parameters") or ())
    if not {"max_tokens", "response_format", "structured_outputs", "reasoning"} <= supported:
        raise ValueError("the approved route lacks the campaign response and token controls")
    inputs, outputs = route["context_length"], route["max_completion_tokens"]
    if (
        type(inputs) is not int or not 0 < inputs <= approval["input_tokens_per_call"]
        or type(outputs) is not int or outputs < approval["output_tokens_per_call"]
    ):
        raise ValueError("the approved route context or completion envelope changed")
    pricing = route["pricing"]
    for key, cap in (("prompt", "input_usd_per_million"), ("completion", "output_usd_per_million")):
        price = Decimal(pricing[key]) * 1_000_000
        if not price.is_finite() or not 0 <= price <= Decimal(approval[cap]):
            raise ValueError("the approved route price exceeds its reservation")
    return route["provider_name"]


def _openrouter_schema(request: dict[str, Any]) -> dict[str, Any]:
    from core.price_volume_agents import _worker_schema_for_request

    schema = deepcopy(_worker_schema_for_request(request))
    fields = schema["properties"]
    for key in ("parent_policy_hash", "parent_agent_hash", "context_sha256"):
        values = request.get("allowed_parent_policy_hashes") if key == "parent_policy_hash" else None
        if not values and key in request:
            values = [request[key]]
        if key in fields and values:
            fields[key]["enum"] = values
    if request.get("evidence_ids"):
        fields["evidence_ids"]["items"]["enum"] = request["evidence_ids"]
    if "prediction" in fields:
        feedback = request.get("sequential_feedback")
        verdict = None if feedback is None else feedback["hypothesis_outcome"]["verdict"]
        fields["prediction"]["properties"]["prior_verdict"] = {
            "type": "null" if verdict is None else "string", "enum": [verdict],
        }
    return schema


def invoke_openrouter(agent, request, *, runtime, worker_dir) -> dict[str, Any]:
    """Make one tool-free request on an exact OpenRouter route with no paid fallback."""
    import httpx

    from core.price_volume_agents import MAX_RESPONSE_BYTES, canonical_json_bytes

    approval = runtime["approval"]
    seconds = approval["seconds_per_call"]
    started = monotonic()

    async def complete():
        async with httpx.AsyncClient(base_url="https://openrouter.ai/api/v1/", timeout=seconds) as client:
            catalog = await client.get(f"models/{approval['model']}/endpoints")
            catalog.raise_for_status()
            provider = _openrouter_route(catalog.json(), approval)
            response = await client.post(
                "chat/completions",
                headers={"Authorization": f"Bearer {_openrouter_key()}"},
                json={
                    "model": approval["model"],
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "Act as a trading-strategy researcher. Apply the supplied agent instruction "
                                "and notes to the request. Follow the fixed experiment contract and response "
                                "schema. Return a single structured response using only the supplied evidence. "
                                "Set prior_verdict to JSON null unless sequential_feedback supplies a verdict, "
                                "in which case copy that verdict and cite its evidence_id. Write CAGR and "
                                "drawdown thresholds as fractions, where 0.01 means one percentage point. "
                                "Use only reported figures and describe untested mechanisms as hypotheses."
                            ),
                        },
                        {
                            "role": "user",
                            "content": canonical_json_bytes({"agent": agent, "request": request}).decode("utf-8"),
                        },
                    ],
                    "provider": {
                        "only": [approval["endpoint"]],
                        "allow_fallbacks": False,
                        "require_parameters": True,
                        "max_price": {
                            "prompt": float(approval["input_usd_per_million"]),
                            "completion": float(approval["output_usd_per_million"]),
                            "request": 0,
                        },
                    },
                    "response_format": {"type": "json_schema", "json_schema": {
                        "name": "m1_research_response", "strict": True, "schema": _openrouter_schema(request),
                    }},
                    "reasoning": {"effort": runtime["reasoning_effort"], "exclude": True},
                    "max_tokens": approval["output_tokens_per_call"],
                    "usage": {"include": True},
                    "tools": [],
                    "plugins": [],
                },
            )
            response.raise_for_status()
            payload = response.json()
            result = {
                "status": "worker_failed", "usage": None,
                "provider_response_id": payload.get("id"), "provider": payload.get("provider"),
            }
            accepted_models = {approval["model"], approval.get("model_snapshot", approval["model"])}
            if payload.get("model") not in accepted_models or payload.get("provider") != provider:
                return {**result, "provider_reason": "unexpected_model_or_provider"}
            usage = payload.get("usage")
            if not isinstance(usage, dict):
                return {**result, "provider_reason": "missing_usage"}
            details = usage.get("prompt_tokens_details") or {}
            input_tokens, output_tokens = usage.get("prompt_tokens"), usage.get("completion_tokens")
            cached = details.get("cached_tokens", 0)
            if (
                type(input_tokens) is not int or input_tokens < 0
                or type(output_tokens) is not int or output_tokens < 0
                or type(cached) is not int or not 0 <= cached <= input_tokens
            ):
                return {**result, "provider_reason": "invalid_usage"}
            result["usage"] = {
                "input_tokens": input_tokens, "output_tokens": output_tokens, "cached_input_tokens": cached,
            }
            cost_value = usage.get("cost")
            if type(cost_value) not in (int, float):
                return {**result, "provider_reason": "missing_provider_cost"}
            cost = Decimal(str(cost_value))
            if not cost.is_finite() or cost < 0:
                return {**result, "provider_reason": "invalid_provider_cost"}
            result["provider_cost_usd"] = str(cost)
            reservation = budget_reservation(approval, 0)
            if (
                input_tokens > reservation["input_tokens"] or output_tokens > reservation["output_tokens"]
                or cost > Decimal(reservation["cost_upper_bound_usd"])
            ):
                return {**result, "status": "budget_violation"}
            choices = payload.get("choices")
            if not isinstance(choices, list) or len(choices) != 1:
                return {**result, "provider_reason": "unexpected_choice_count"}
            choice = choices[0]
            finish = choice.get("finish_reason")
            if finish == "length":
                return {**result, "status": "response_too_large"}
            message = choice.get("message") or {}
            if finish != "stop" or message.get("tool_calls"):
                return {**result, "provider_reason": finish}
            content = message.get("content")
            if not isinstance(content, str):
                return {**result, "status": "missing_final_message"}
            if len(content.encode("utf-8")) > MAX_RESPONSE_BYTES:
                return {**result, "status": "response_too_large"}
            result["response_text"] = content
            try:
                result.update(status="complete", response=json.loads(content))
            except ValueError:
                result["status"] = "malformed_response"
            return result

    async def bounded():
        return await asyncio.wait_for(complete(), timeout=seconds)

    try:
        result = asyncio.run(bounded())
    except TimeoutError:
        result = {"status": "timeout", "usage": None}
    except httpx.HTTPStatusError as exc:
        result = {
            "status": "worker_failed", "usage": None, "http_status": exc.response.status_code,
            "http_method": exc.request.method,
        }
        retry_after = exc.response.headers.get("retry-after", "")
        if retry_after.isdigit() and len(retry_after) <= 8:
            result["retry_after_seconds"] = int(retry_after)
        if exc.response.headers.get("x-should-retry", "").strip().lower() == "false":
            result["retry_allowed"] = False
    except Exception as exc:
        result = {"status": "worker_failed", "usage": None, "error_type": type(exc).__name__}
    result["elapsed_seconds"] = monotonic() - started
    return result

def invoke_responses(agent, request, *, runtime, worker_dir) -> dict[str, Any]:
    """Perform one counted structured response with no tools, server memory or retries."""
    from openai import AsyncOpenAI

    from core.price_volume_agents import MAX_RESPONSE_BYTES, _worker_schema_for_request, canonical_json_bytes

    approval = runtime["approval"]
    seconds = approval["seconds_per_call"]
    started = time.monotonic()

    async def complete():
        async with AsyncOpenAI(
            api_key=os.environ["OPENAI_API_KEY"], base_url="https://api.openai.com/v1",
            max_retries=0, timeout=seconds,
        ) as client:
            packet = {
                "model": approval["model"],
                "input": canonical_json_bytes({"agent": agent, "request": request}).decode("utf-8"),
                "instructions": (
                    "Act as a trading-strategy researcher. Read the supplied agent instruction and notes "
                    "and apply them to the supplied request. The fixed experiment contract and response "
                    "schema take precedence. Return one structured response using only supplied evidence."
                ),
                "reasoning": {"effort": runtime["reasoning_effort"]},
                "text": {"format": {
                    "type": "json_schema", "name": "m1_research_response", "strict": True,
                    "schema": _worker_schema_for_request(request),
                }},
                "tools": [],
                "truncation": "disabled",
            }
            count = await client.responses.input_tokens.count(**packet)
            if type(count.input_tokens) is not int or not 0 < count.input_tokens <= approval["input_tokens_per_call"]:
                return {"status": "input_limit", "usage": None, "counted_input_tokens": count.input_tokens}
            response = await client.responses.create(
                **packet, max_output_tokens=approval["output_tokens_per_call"], store=False,
                service_tier="default",
            )
            result = {"status": "worker_failed", "usage": None, "provider_response_id": response.id}
            if response.model != approval["model"] or response.usage is None:
                return result
            usage = response.usage
            result["usage"] = {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cached_input_tokens": usage.input_tokens_details.cached_tokens,
            }
            if (
                usage.input_tokens > approval["input_tokens_per_call"]
                or usage.output_tokens > approval["output_tokens_per_call"]
            ):
                result["status"] = "budget_violation"
                return result
            if any(item.type not in {"message", "reasoning"} for item in response.output):
                result["status"] = "unexpected_event"
                return result
            if response.status != "completed":
                result["provider_status"] = response.status
                result["provider_reason"] = getattr(response.incomplete_details, "reason", None)
                if result["provider_reason"] == "max_output_tokens":
                    result["status"] = "response_too_large"
                return result
            text = response.output_text
            if len(text.encode("utf-8")) > MAX_RESPONSE_BYTES:
                result["status"] = "response_too_large"
                return result
            result["response_text"] = text
            try:
                result.update(status="complete", response=json.loads(text))
            except (ValueError, TypeError):
                result["status"] = "malformed_response"
            return result

    try:
        async def bounded():
            return await asyncio.wait_for(complete(), timeout=seconds)

        result = asyncio.run(bounded())
    except TimeoutError:
        result = {"status": "timeout", "usage": None}
    except Exception as exc:
        result = {
            "status": "worker_failed", "usage": None, "error_type": type(exc).__name__,
            "http_status": getattr(exc, "status_code", None), "provider_code": getattr(exc, "code", None),
        }
    result["elapsed_seconds"] = time.monotonic() - started
    return result
