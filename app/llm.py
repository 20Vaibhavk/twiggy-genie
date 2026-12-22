"""The LLM client (Gemini free tier) and the JSON-Schema bridge.

The tool definitions the model sees are generated from the same pydantic models the
MCP server publishes, so the two surfaces cannot drift apart.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import httpx

from . import config

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"


class LLMError(RuntimeError):
    pass


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens

    @property
    def cost_usd(self) -> float:
        return (
            self.prompt_tokens / 1_000_000 * config.LLM_PRICE_INPUT_PER_MTOK
            + self.completion_tokens / 1_000_000 * config.LLM_PRICE_OUTPUT_PER_MTOK
        )


@dataclass
class Turn:
    """One model turn: the parts to append to history plus what the caller must act on."""

    parts: list[dict] = field(default_factory=list)
    function_calls: list[dict] = field(default_factory=list)
    text: str = ""
    usage: Usage = field(default_factory=Usage)


def _convert_schema(node: Any, defs: dict) -> Any:
    """Turn a pydantic JSON Schema into the subset Gemini accepts."""
    if isinstance(node, list):
        return [_convert_schema(item, defs) for item in node]
    if not isinstance(node, dict):
        return node

    if "$ref" in node:
        name = node["$ref"].split("/")[-1]
        return _convert_schema(defs.get(name, {}), defs)

    out: dict[str, Any] = {}
    if "anyOf" in node:
        options = [o for o in node["anyOf"] if o.get("type") != "null"]
        nullable = any(o.get("type") == "null" for o in node["anyOf"])
        if len(options) == 1:
            out = _convert_schema(options[0], defs)
            if nullable:
                out["nullable"] = True
            return out
        return {"anyOf": [_convert_schema(o, defs) for o in options]}

    for key in ("type", "description", "enum", "minimum", "maximum", "format"):
        if key in node:
            out[key] = node[key]
    if "properties" in node:
        out["type"] = "object"
        out["properties"] = {k: _convert_schema(v, defs) for k, v in node["properties"].items()}
        if node.get("required"):
            out["required"] = node["required"]
    if "items" in node:
        out["items"] = _convert_schema(node["items"], defs)
    if "default" in node and "type" in out and out["type"] != "object":
        out["default"] = node["default"]
    return out


def function_declarations(tools: dict[str, dict]) -> list[dict]:
    """Build Gemini functionDeclarations from {name: {"description", "schema": <pydantic model>}}."""
    declarations = []
    for name, spec in tools.items():
        schema = spec["schema"].model_json_schema()
        defs = schema.get("$defs", {})
        params = {"type": "object", "properties": {}, "required": []}
        for prop, prop_schema in schema.get("properties", {}).items():
            params["properties"][prop] = _convert_schema(prop_schema, defs)
        params["required"] = schema.get("required", [])
        declarations.append({
            "name": name,
            "description": spec["description"],
            "parameters": params,
        })
    return declarations


def _body(system: str, contents: list[dict], declarations: list[dict] | None) -> dict:
    body: dict[str, Any] = {
        "systemInstruction": {"role": "user", "parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 1200},
    }
    if declarations:
        body["tools"] = [{"functionDeclarations": declarations}]
    return body


def _usage(payload: dict) -> Usage:
    meta = payload.get("usageMetadata") or {}
    return Usage(
        prompt_tokens=int(meta.get("promptTokenCount") or 0),
        completion_tokens=int(meta.get("candidatesTokenCount") or 0),
    )


async def stream_turn(system: str, contents: list[dict], declarations: list[dict] | None) -> AsyncIterator[dict]:
    """Yield {"type": "text", "text": delta} events, then one {"type": "turn", "turn": Turn}."""
    if not config.LLM_API_KEY:
        raise LLMError(
            "No LLM key is configured. Set LLM_API_KEY (a free Google AI Studio key) on the server."
        )
    url = f"{GEMINI_ENDPOINT}/{config.LLM_MODEL}:streamGenerateContent?alt=sse"
    turn = Turn()
    delays = [4, 8, 15, 25]
    for attempt in range(len(delays) + 1):
        try:
            async for event in _stream_once(url, system, contents, declarations, turn):
                yield event
            return
        except LLMError as exc:
            message = str(exc)
            rate_limited = "LLM request failed (429" in message
            server_error = "LLM request failed (5" in message
            if attempt == len(delays) or not (rate_limited or server_error):
                if rate_limited:
                    raise LLMError(
                        "The free-tier model is rate-limited right now. Give it a minute and try again; "
                        "the cart and the order are safe."
                    ) from exc
                raise
            await asyncio.sleep(delays[attempt])


async def _stream_once(url: str, system: str, contents: list[dict],
                       declarations: list[dict] | None, turn: Turn) -> AsyncIterator[dict]:
    async with httpx.AsyncClient(timeout=config.LLM_TIMEOUT_SECONDS) as client:
        async with client.stream(
            "POST", url,
            headers={"x-goog-api-key": config.LLM_API_KEY, "Content-Type": "application/json"},
            json=_body(system, contents, declarations),
        ) as response:
            if response.status_code >= 400:
                detail = (await response.aread()).decode("utf-8", "replace")[:400]
                raise LLMError(f"LLM request failed ({response.status_code}): {detail}")
            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk in {"", "[DONE]"}:
                    continue
                try:
                    payload = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                turn.usage.add(_usage(payload))
                for candidate in payload.get("candidates", []):
                    for part in (candidate.get("content") or {}).get("parts", []) or []:
                        if "text" in part and part["text"]:
                            turn.text += part["text"]
                            turn.parts.append(part)
                            yield {"type": "text", "text": part["text"]}
                        elif "functionCall" in part:
                            call = part["functionCall"]
                            turn.function_calls.append({
                                "name": call.get("name"),
                                "args": call.get("args") or {},
                                "id": call.get("id") or "",
                            })
                            turn.parts.append(part)
    yield {"type": "turn", "turn": turn}
