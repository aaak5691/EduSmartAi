"""The only file that talks to an AI service. The rest of the app calls `ask`.

Production uses Claude. Development uses NVIDIA's free service, whose terms allow trials only and
which may keep what it is sent.
"""

import json
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx2
from anthropic import APIConnectionError, APIStatusError, AsyncAnthropic

from app.config import settings

logger = logging.getLogger("uvicorn.error")

NVIDIA_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
# Room for a long paper with its answer key, and for the model's thinking.
MAX_OUTPUT_TOKENS = 32_000
# Between two pieces of the answer. The caller limits the whole time.
TIMEOUT = httpx2.Timeout(120, connect=15)

# US dollars for a million input and output tokens, from Anthropic's price list of December 2026.
CLAUDE_PRICES = {
    "claude-fable-5-2": (Decimal(8), Decimal(40)),
    "claude-opus-5-6": (Decimal(4), Decimal(20)),
    "claude-opus-5-5": (Decimal(4), Decimal(20)),
    "claude-opus-5": (Decimal(5), Decimal(25)),
    "claude-opus-4-8": (Decimal(5), Decimal(25)),
    "claude-sonnet-5-6": (Decimal(2), Decimal(10)),
    "claude-sonnet-5-5": (Decimal(2), Decimal(10)),
    "claude-sonnet-5": (Decimal(2), Decimal(10)),
    "claude-haiku-5-5": (Decimal("0.1"), Decimal("0.5")),
}
# A model that is not listed counts at the highest price, so a limit is never passed unseen.
HIGHEST_PRICE = max(CLAUDE_PRICES.values())


class Unavailable(Exception):
    """The service did not answer. The same request may work later."""


@dataclass
class Usage:
    model: str
    input_tokens: int
    output_tokens: int
    cost: Decimal


@dataclass
class Reply:
    # None if the answer was cut off or was not in the form that was asked for.
    data: Any = None
    # The model refused to answer.
    declined: bool = False
    usage: list[Usage] = field(default_factory=list)


def is_ready() -> bool:
    if settings.ai_provider == "claude":
        return bool(settings.anthropic_api_key)
    return bool(settings.nvidia_api_key)


async def ask(system: str, prompt: str, schema: dict[str, Any]) -> Reply:
    """Raises Unavailable if there is no answer."""
    if not is_ready():
        raise Unavailable("no API key is set")
    if settings.ai_provider == "claude":
        return await _ask_claude(system, prompt, schema)
    return await _ask_nvidia(system, prompt, schema)


def _claude_usage(model: str, input_tokens: int, output_tokens: int) -> Usage:
    input_price, output_price = CLAUDE_PRICES.get(model, HIGHEST_PRICE)
    cost = (input_tokens * input_price + output_tokens * output_price) / 1_000_000
    return Usage(model, input_tokens, output_tokens, cost)


async def _ask_claude(system: str, prompt: str, schema: dict[str, Any]) -> Reply:
    try:
        async with (
            AsyncAnthropic(api_key=settings.anthropic_api_key, timeout=TIMEOUT) as client,
            client.beta.messages.stream(
                model=settings.claude_model,
                max_tokens=MAX_OUTPUT_TOKENS,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_config={
                    "effort": "medium",
                    "format": {"type": "json_schema", "schema": schema},
                },
                # If the model declines a harmless request by mistake, another model answers it.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ) as stream,
        ):
            message = await stream.get_final_message()
    except APIStatusError as error:
        logger.warning("Claude answered %s %s: %s", error.status_code, error.type, error.message)
        raise Unavailable("Claude returned an error") from error
    except (APIConnectionError, httpx2.HTTPError) as error:
        logger.warning("Claude could not be reached: %r", error)
        raise Unavailable("Claude could not be reached") from error

    if message.stop_reason is None:
        logger.warning("Claude stopped in the middle of an answer")
        raise Unavailable("Claude stopped in the middle of an answer")

    # With a fallback there is one entry for each model that ran.
    attempts = [
        _claude_usage(
            getattr(entry, "model", message.model), entry.input_tokens, entry.output_tokens
        )
        for entry in message.usage.iterations or []
    ]
    reply = Reply(
        declined=message.stop_reason == "refusal",
        usage=attempts
        or [_claude_usage(message.model, message.usage.input_tokens, message.usage.output_tokens)],
    )
    if message.stop_reason == "end_turn":
        reply.data = _read_json("".join(b.text for b in message.content if b.type == "text"))
    return reply


async def _ask_nvidia(system: str, prompt: str, schema: dict[str, Any]) -> Reply:
    """NVIDIA's service does not enforce a schema for every model, so the prompt carries it."""
    request = {
        "model": settings.nvidia_model,
        "messages": [
            {
                "role": "system",
                "content": f"{system}\n\nAnswer with one JSON object and nothing else. It must"
                f" match this JSON Schema:\n{json.dumps(schema)}",
            },
            {"role": "user", "content": prompt},
        ],
        "max_tokens": MAX_OUTPUT_TOKENS,
        "stream": True,
    }
    headers = {"Authorization": f"Bearer {settings.nvidia_api_key}", "Accept": "text/event-stream"}
    text, finished = "", None
    usage: dict[str, Any] = {}
    try:
        async with (
            httpx2.AsyncClient(timeout=TIMEOUT) as client,
            client.stream("POST", NVIDIA_URL, json=request, headers=headers) as response,
        ):
            if response.status_code != 200:
                detail = (await response.aread())[:500]
                logger.warning("NVIDIA answered %s: %r", response.status_code, detail)
                raise Unavailable("NVIDIA returned an error")
            async for line in response.aiter_lines():
                event = line.removeprefix("data:").strip()
                if not line.startswith("data:") or event == "[DONE]":
                    continue
                chunk = json.loads(event)
                usage = chunk.get("usage") or usage
                for choice in chunk.get("choices") or []:
                    text += (choice.get("delta") or {}).get("content") or ""
                    finished = choice.get("finish_reason") or finished
    except (httpx2.HTTPError, ValueError) as error:
        logger.warning("NVIDIA could not be reached: %r", error)
        raise Unavailable("NVIDIA could not be reached") from error
    if finished is None:
        logger.warning("NVIDIA stopped in the middle of an answer")
        raise Unavailable("NVIDIA stopped in the middle of an answer")
    return Reply(
        data=_read_json(text) if finished == "stop" else None,
        usage=[
            # Free of charge.
            Usage(
                settings.nvidia_model,
                usage.get("prompt_tokens") or 0,
                usage.get("completion_tokens") or 0,
                Decimal(0),
            )
        ],
    )


def _read_json(text: str) -> Any:
    """Skips anything around the object, such as a code fence."""
    try:
        return json.loads(text[text.index("{") : text.rindex("}") + 1])
    except ValueError:
        return None
