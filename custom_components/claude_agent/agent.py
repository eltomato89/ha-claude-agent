"""Agent loop: Claude + ha-mcp tools + built-in planning tools."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
import json
import logging
import time
from typing import TYPE_CHECKING, Any

import anthropic

from .const import MODEL_PRICING, PERM_READ, PERM_WRITE
from .mcp_client import McpError, McpSession, tool_allowed
from .tools import BUILTIN_TOOLS, RunContext, async_call_builtin, builtin_tool_definitions

if TYPE_CHECKING:
    from .runtime import ClaudeAgentRuntime

_LOGGER = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class AgentSettings:
    """Per-run model settings."""

    model: str
    effort: str
    max_turns: int
    max_tokens: int
    permissions: set[str]
    tool_allow: list[str] = field(default_factory=list)
    tool_deny: list[str] = field(default_factory=list)


@dataclass
class RunResult:
    """Outcome of an agent run."""

    status: str  # ok | error | max_turns | refusal
    text: str
    messages: list[Any]
    usage: dict[str, int]
    cost_usd: float
    tool_calls: list[dict[str, Any]]
    duration_s: float
    error: str | None = None


def _cost(model: str, usage: dict[str, int]) -> float:
    price = MODEL_PRICING.get(model)
    if not price:
        return 0.0
    inp, out, cache_read, cache_write = price
    return round(
        (
            usage.get("input_tokens", 0) * inp
            + usage.get("output_tokens", 0) * out
            + usage.get("cache_read_input_tokens", 0) * cache_read
            + usage.get("cache_creation_input_tokens", 0) * cache_write
        )
        / 1_000_000,
        5,
    )


def _add_usage(total: dict[str, int], usage: Any) -> None:
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    ):
        total[key] = total.get(key, 0) + (getattr(usage, key, 0) or 0)


async def async_run_agent(
    runtime: ClaudeAgentRuntime,
    settings: AgentSettings,
    system_prompt: str,
    messages: list[Any],
    ctx: RunContext,
) -> RunResult:
    """Run the tool loop until Claude is done. ``messages`` must end with a user turn."""
    started = time.monotonic()
    usage: dict[str, int] = {}
    tool_log: list[dict[str, Any]] = []
    messages = list(messages)
    model = settings.model

    async with AsyncExitStack() as stack:
        mcp: McpSession | None = None
        mcp_tools: list[dict[str, Any]] = []
        perms = settings.permissions
        if runtime.mcp_url and perms & {PERM_READ, PERM_WRITE}:
            try:
                mcp = await stack.enter_async_context(McpSession(runtime.mcp_http_client, runtime.mcp_url))
            except McpError as err:
                _LOGGER.warning("%s", err)
                return RunResult(
                    "error", "", messages, usage, 0.0, tool_log,
                    time.monotonic() - started, error=str(err),
                )
            allowed = {
                t.name
                for t in mcp.tools
                if t.name not in BUILTIN_TOOLS
                and tool_allowed(
                    t.name,
                    allow_read=PERM_READ in perms,
                    allow_write=PERM_WRITE in perms and not ctx.dry_run,
                    allow_patterns=settings.tool_allow,
                    deny_patterns=settings.tool_deny,
                )
            }
            mcp_tools = mcp.anthropic_tools(allowed)

        tools = builtin_tool_definitions(perms) + mcp_tools
        builtin_names = {t["name"] for t in builtin_tool_definitions(perms)}
        mcp_names = {t["name"] for t in mcp_tools}

        request: dict[str, Any] = {
            "model": model,
            "max_tokens": settings.max_tokens,
            # Stable prefix (tools + system) is cached; volatile data lives in messages.
            "system": [
                {"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}
            ],
            "output_config": {"effort": settings.effort},
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            request["tools"] = tools
        if runtime.refusal_fallback and model != "claude-haiku-5-5":
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"

        text = ""
        for _turn in range(settings.max_turns):
            try:
                response = await runtime.client.beta.messages.create(
                    messages=messages, **request
                )
            except anthropic.APIStatusError as err:
                _LOGGER.error("Anthropic API error: %s", err)
                return RunResult(
                    "error", text, messages, usage, _cost(model, usage), tool_log,
                    time.monotonic() - started, error=f"{err.status_code}: {err.message}",
                )
            except anthropic.APIConnectionError as err:
                return RunResult(
                    "error", text, messages, usage, _cost(model, usage), tool_log,
                    time.monotonic() - started, error=f"connection error: {err}",
                )

            _add_usage(usage, response.usage)
            messages.append({"role": "assistant", "content": response.content})
            turn_text = "\n".join(
                b.text for b in response.content if b.type == "text" and b.text
            )
            if turn_text:
                text = turn_text

            if response.stop_reason == "refusal":
                return RunResult(
                    "refusal", text, messages, usage, _cost(model, usage), tool_log,
                    time.monotonic() - started, error="request declined by the model",
                )
            if response.stop_reason == "pause_turn":
                continue
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason != "tool_use" or not tool_uses:
                if response.stop_reason == "max_tokens":
                    _LOGGER.warning("Run %s hit max_tokens", ctx.run_id)
                break

            async def _exec(block: Any) -> dict[str, Any]:
                args = block.input if isinstance(block.input, dict) else {}
                if block.name in builtin_names:
                    result, is_error = await async_call_builtin(runtime, ctx, block.name, args)
                elif mcp is not None and block.name in mcp_names:
                    if not runtime.mcp_call_allowed(args):
                        result, is_error = (
                            "Not allowed: this call touches a blocked entity. Use "
                            "schedule_battery_mode for the home battery.",
                            True,
                        )
                    else:
                        try:
                            result, is_error = await mcp.call(block.name, args)
                        except Exception as err:  # noqa: BLE001 - surface to the model
                            result, is_error = f"Tool failed: {err}", True
                else:
                    result, is_error = f"Tool {block.name} is not available", True
                tool_log.append(
                    {
                        "tool": block.name,
                        "input": json.dumps(args, ensure_ascii=False)[:500],
                        "error": is_error,
                        "result": result[:300],
                    }
                )
                return {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": result,
                    "is_error": is_error,
                }

            # Read-only tools may run concurrently; built-ins (which plan/act) stay ordered.
            results: list[dict[str, Any]] = []
            if any(b.name in builtin_names for b in tool_uses):
                for block in tool_uses:
                    results.append(await _exec(block))
            else:
                results = list(await asyncio.gather(*(_exec(b) for b in tool_uses)))
            messages.append({"role": "user", "content": results})
        else:
            return RunResult(
                "max_turns", text, messages, usage, _cost(model, usage), tool_log,
                time.monotonic() - started, error=f"stopped after {settings.max_turns} turns",
            )

    return RunResult(
        "ok", text, messages, usage, _cost(model, usage), tool_log,
        time.monotonic() - started,
    )
