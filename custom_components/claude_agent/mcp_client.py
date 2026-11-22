"""Client for the ha-mcp server (streamable HTTP)."""

from __future__ import annotations

from contextlib import AsyncExitStack
from fnmatch import fnmatch
import json
import logging
from typing import Any

import httpx

from .const import WRITE_TOOL_MARKERS

_LOGGER = logging.getLogger(__name__)

MAX_RESULT_CHARS = 40_000


class McpError(Exception):
    """Raised when the MCP server cannot be used."""


def _field(obj: Any, *names: str) -> Any:
    """Read a field that is camelCase in mcp 1.x and snake_case in newer releases."""
    for name in names:
        value = getattr(obj, name, None)
        if value is not None:
            return value
    return None


def is_write_tool(name: str) -> bool:
    """Heuristic: does this ha-mcp tool change state?"""
    lowered = name.lower()
    if lowered.startswith(("ha_get", "ha_list", "ha_search", "ha_eval")):
        return False
    return any(marker in lowered for marker in WRITE_TOOL_MARKERS)


def tool_allowed(
    name: str,
    *,
    allow_read: bool,
    allow_write: bool,
    allow_patterns: list[str],
    deny_patterns: list[str],
) -> bool:
    """Apply permission categories and allow/deny glob lists."""
    if any(fnmatch(name, p) for p in allow_patterns):
        return True
    if any(fnmatch(name, p) for p in deny_patterns):
        return False
    return allow_write if is_write_tool(name) else allow_read


class McpSession:
    """One MCP session for the lifetime of an agent run (async context manager)."""

    def __init__(self, http_client: httpx.AsyncClient, url: str) -> None:
        self._http_client = http_client
        self._url = url
        self._stack: AsyncExitStack | None = None
        self._session: Any = None
        self.tools: list[Any] = []

    async def __aenter__(self) -> McpSession:
        # Imported lazily: the mcp package is heavy and only needed during runs.
        from mcp import ClientSession  # noqa: PLC0415

        from mcp.client.streamable_http import streamable_http_client  # noqa: PLC0415

        self._stack = AsyncExitStack()
        try:
            streams = await self._stack.enter_async_context(
                streamable_http_client(self._url, http_client=self._http_client)
            )
            read, write = streams[0], streams[1]
            self._session = await self._stack.enter_async_context(
                ClientSession(read, write)
            )
            await self._session.initialize()
            result = await self._session.list_tools()
            self.tools = list(result.tools)
        except BaseException as err:
            await self._stack.aclose()
            if isinstance(err, Exception):
                raise McpError(f"Cannot connect to ha-mcp at {self._url}: {err}") from err
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._stack:
            await self._stack.aclose()

    def anthropic_tools(self, allowed: set[str]) -> list[dict[str, Any]]:
        """MCP tools in Anthropic tool format (sorted for stable caching)."""
        out = []
        for tool in sorted(self.tools, key=lambda t: t.name):
            if tool.name not in allowed:
                continue
            out.append(
                {
                    "name": tool.name,
                    "description": (tool.description or "")[:4000],
                    "input_schema": _field(tool, "inputSchema", "input_schema")
                    or {"type": "object", "properties": {}},
                }
            )
        return out

    async def call(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        """Call a tool. Returns (text, is_error)."""
        result = await self._session.call_tool(name, arguments)
        parts: list[str] = []
        for block in result.content or []:
            text = getattr(block, "text", None)
            if text is not None:
                parts.append(text)
            else:
                parts.append(json.dumps(block.model_dump(mode="json"), default=str))
        structured = _field(result, "structuredContent", "structured_content")
        if not parts and structured is not None:
            parts.append(json.dumps(structured, default=str))
        text = "\n".join(parts) or "(empty result)"
        if len(text) > MAX_RESULT_CHARS:
            text = (
                text[:MAX_RESULT_CHARS]
                + f"\n... [result cut at {MAX_RESULT_CHARS} of {len(text)} characters;"
                " query more specifically, e.g. a single entity or a template]"
            )
        return text, bool(_field(result, "isError", "is_error"))
