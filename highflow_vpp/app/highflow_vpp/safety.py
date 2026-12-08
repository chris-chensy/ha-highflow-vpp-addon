"""The read-only guarantee.

Every MCP request passes through :func:`assert_request_allowed` before it is sent.
Only the read tools listed here can ever be called; anything else, in particular
the battery plan and schedule tools, raises before a byte leaves the add-on.
"""

from __future__ import annotations

from typing import Any

ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        "list_power_stations",
        "get_realtime_data",
        "get_energy_summary",
        "get_daily_energy",
        "get_energy_forecast",
        "get_aemo_prices",
        "get_plan_status",
        "list_bills",
    }
)

# JSON-RPC methods the client may send. tools/call is further limited to ALLOWED_TOOLS.
ALLOWED_METHODS: frozenset[str] = frozenset(
    {"initialize", "notifications/initialized", "tools/list", "tools/call", "ping"}
)


class ToolNotAllowedError(PermissionError):
    """Raised when anything tries to call an MCP tool outside the read-only allowlist."""


def assert_tool_allowed(name: Any) -> None:
    if not isinstance(name, str) or name not in ALLOWED_TOOLS:
        raise ToolNotAllowedError(
            f"Refusing to call MCP tool {name!r}: this add-on is read-only and only "
            f"calls {', '.join(sorted(ALLOWED_TOOLS))}"
        )


def assert_request_allowed(message: dict[str, Any]) -> None:
    method = message.get("method")
    if method not in ALLOWED_METHODS:
        raise ToolNotAllowedError(f"Refusing to send MCP method {method!r}")
    if method == "tools/call":
        params = message.get("params") or {}
        assert_tool_allowed(params.get("name"))
