"""Tool-free Responses transport for an explicitly approved M1 campaign."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


def load_model_approval(path: Path) -> dict[str, Any]:
    approval = json.loads(path.read_text(encoding="utf-8"))
    required = {
        "model", "input_tokens_per_call", "output_tokens_per_call", "total_tokens",
        "input_usd_per_million", "output_usd_per_million", "total_usd",
        "seconds_per_call", "total_worker_seconds",
    }
    if not isinstance(approval, dict) or set(approval) != required:
        raise ValueError("approval must name the model and all token, cost and execution limits")
    model = approval["model"]
    if not isinstance(model, str) or not re.fullmatch(r"[a-z0-9.\-]+-\d{4}-\d{2}-\d{2}", model):
        raise ValueError("approval must pin a dated API model snapshot")
    if any(
        type(approval[key]) is not int or approval[key] <= 0
        for key in ("input_tokens_per_call", "output_tokens_per_call", "total_tokens",
                    "seconds_per_call", "total_worker_seconds")
    ):
        raise ValueError("approval token and second limits must be positive integers")
    if approval["seconds_per_call"] > 180 or approval["output_tokens_per_call"] < 16:
        raise ValueError("use at most 180 seconds and at least 16 output tokens per call")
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
    calls = prior_calls + 1
    if (
        calls * (inputs + outputs) > approval["total_tokens"]
        or calls * cost > Decimal(approval["total_usd"])
        or calls * seconds > approval["total_worker_seconds"]
    ):
        raise CampaignBlocked("approved worker token, cost or execution budget cannot reserve the next call")
    return {"input_tokens": inputs, "output_tokens": outputs, "cost_upper_bound_usd": str(cost), "seconds": seconds}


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
