"""Minimal MCP client over Streamable HTTP, restricted to the read-only allowlist."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from typing import Any, Protocol

import aiohttp

from . import __version__
from .const import MCP_PROTOCOL_VERSION
from .oauth import parse_www_authenticate
from .safety import assert_request_allowed, assert_tool_allowed

_LOGGER = logging.getLogger(__name__)
_TIMEOUT = aiohttp.ClientTimeout(total=60)


class McpError(Exception):
    """Protocol or transport error; the message is safe to log."""


class McpAuthError(McpError):
    """The server still answers 401 after a token refresh."""


class InsufficientScope(McpError):
    """The server answered 403 insufficient_scope."""


class McpToolError(McpError):
    """The tool ran but reported an error (isError: true)."""


class TokenProvider(Protocol):
    async def access_token(self) -> str: ...

    async def refresh(self, stale_token: str | None = None) -> None: ...


def parse_sse(body: str) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        data_lines = [line[5:].lstrip() for line in block.split("\n") if line.startswith("data:")]
        if not data_lines:
            continue
        try:
            parsed = json.loads("\n".join(data_lines))
        except ValueError:
            continue
        if isinstance(parsed, list):
            messages.extend(m for m in parsed if isinstance(m, dict))
        elif isinstance(parsed, dict):
            messages.append(parsed)
    return messages


def decode_tool_result(result: dict[str, Any]) -> Any:
    """Turn a tools/call result into Python data (structuredContent, else JSON text)."""
    if not isinstance(result, dict):
        raise McpError("Malformed tool result")
    texts = [c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict) and c.get("type") == "text"]
    if result.get("isError"):
        message = " ".join(texts)[:300] or "tool reported an error"
        raise McpToolError(message)
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    joined = "".join(texts).strip()
    if not joined:
        return None
    try:
        return json.loads(joined)
    except ValueError:
        return joined


class McpClient:
    def __init__(self, session: aiohttp.ClientSession, url: str, tokens: TokenProvider) -> None:
        self._session = session
        self._url = url
        self._tokens = tokens
        self._ids = itertools.count(1)
        self._session_id: str | None = None
        self._protocol_version: str | None = None
        self._initialized = False
        self._init_lock = asyncio.Lock()
        self.server_info: dict[str, Any] = {}

    def reset(self) -> None:
        self._session_id = None
        self._protocol_version = None
        self._initialized = False

    async def _send(self, message: dict[str, Any], *, _retried: bool = False) -> dict[str, Any] | None:
        assert_request_allowed(message)
        token = await self._tokens.access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        try:
            async with self._session.post(self._url, json=message, headers=headers, timeout=_TIMEOUT) as resp:
                if resp.status == 401:
                    if _retried:
                        raise McpAuthError("HighFlow rejected the access token")
                    await self._tokens.refresh(stale_token=token)
                    return await self._send(message, _retried=True)
                if resp.status == 403:
                    challenge = parse_www_authenticate(resp.headers.get("WWW-Authenticate", ""))
                    if challenge.get("error") == "insufficient_scope":
                        raise InsufficientScope("HighFlow says the granted scope is insufficient")
                    raise McpError("HighFlow answered 403 Forbidden")
                if (
                    resp.status == 404
                    and self._session_id
                    and message.get("method")
                    not in (
                        "initialize",
                        "notifications/initialized",
                    )
                ):
                    if _retried:
                        raise McpError("MCP session expired")
                    self.reset()
                    await self.initialize()
                    return await self._send(message, _retried=True)
                if resp.status == 202:
                    return None
                if resp.status >= 400:
                    raise McpError(f"MCP server answered HTTP {resp.status}")
                session_id = resp.headers.get("Mcp-Session-Id")
                if session_id:
                    self._session_id = session_id
                if "id" not in message:
                    return None
                content_type = resp.headers.get("Content-Type", "")
                body = await resp.text()
        except (TimeoutError, aiohttp.ClientError) as err:
            raise McpError(f"Could not reach the MCP server ({type(err).__name__})") from err

        if "text/event-stream" in content_type:
            candidates = parse_sse(body)
        else:
            try:
                parsed = json.loads(body)
            except ValueError as err:
                raise McpError("MCP server returned invalid JSON") from err
            candidates = parsed if isinstance(parsed, list) else [parsed]
        for candidate in candidates:
            if isinstance(candidate, dict) and candidate.get("id") == message["id"]:
                if "error" in candidate:
                    error = candidate["error"] or {}
                    raise McpError(f"MCP error {error.get('code')}: {str(error.get('message'))[:200]}")
                return candidate.get("result") or {}
        raise McpError("MCP server sent no response for the request")

    async def initialize(self) -> None:
        async with self._init_lock:
            if self._initialized:
                return
            result = await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": next(self._ids),
                    "method": "initialize",
                    "params": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "ha-highflow-vpp-addon", "version": __version__},
                    },
                }
            )
            result = result or {}
            self._protocol_version = result.get("protocolVersion") or MCP_PROTOCOL_VERSION
            self.server_info = result.get("serverInfo") or {}
            await self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self._initialized = True
            _LOGGER.info(
                "Connected to MCP server %s (protocol %s)",
                self.server_info.get("name", "?"),
                self._protocol_version,
            )

    async def list_tool_names(self) -> list[str]:
        await self.initialize()
        result = await self._send({"jsonrpc": "2.0", "id": next(self._ids), "method": "tools/list"})
        return [t.get("name") for t in (result or {}).get("tools", []) if isinstance(t, dict)]

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        assert_tool_allowed(name)
        await self.initialize()
        result = await self._send(
            {
                "jsonrpc": "2.0",
                "id": next(self._ids),
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments or {}},
            }
        )
        return decode_tool_result(result or {})
