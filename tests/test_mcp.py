from __future__ import annotations

import pytest

from highflow_vpp.mcp_client import McpToolError, decode_tool_result, parse_sse
from highflow_vpp.safety import ALLOWED_TOOLS, ToolNotAllowedError, assert_request_allowed

from .conftest import sign_in

CONTROL_TOOLS = [
    "check_battery_plan",
    "list_battery_plans",
    "list_battery_schedules",
    "create_battery_plan",
    "change_battery_plan",
    "cancel_battery_plan",
    "create_battery_schedule",
    "change_battery_schedule",
    "cancel_battery_schedule",
    "stop_battery_schedule",
]
OTHER_NOT_ALLOWED = [
    "get_power_station",
    "get_bill",
    "list_knowledge",
    "read_article",
    "get_weather_forecast",
    "get_forecast_performance",
    "",
    None,
    "GET_REALTIME_DATA",
]


def test_allowlist_is_exactly_the_read_tools():
    assert ALLOWED_TOOLS == {
        "list_power_stations",
        "get_realtime_data",
        "get_energy_summary",
        "get_daily_energy",
        "get_energy_forecast",
        "get_aemo_prices",
        "get_plan_status",
        "list_bills",
    }
    assert not any("battery" in tool or "schedule" in tool for tool in ALLOWED_TOOLS)


@pytest.mark.parametrize("tool", CONTROL_TOOLS + OTHER_NOT_ALLOWED)
async def test_call_tool_refuses_tools_outside_allowlist(tool, mcp, oauth, session, mock_state):
    await sign_in(oauth, session)
    with pytest.raises(ToolNotAllowedError):
        await mcp.call_tool(tool, {"powerStationId": "x"})
    assert tool not in mock_state.tools_called
    assert all(m.get("method") != "tools/call" for m in mock_state.mcp_requests)


@pytest.mark.parametrize("tool", CONTROL_TOOLS)
async def test_low_level_send_also_refuses_control_tools(tool, mcp, oauth, session, mock_state):
    await sign_in(oauth, session)
    message = {"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": tool, "arguments": {}}}
    with pytest.raises(ToolNotAllowedError):
        await mcp._send(message)
    assert mock_state.tools_called == []


@pytest.mark.parametrize("method", ["resources/read", "prompts/get", "sampling/createMessage", None])
def test_unknown_methods_are_refused(method):
    with pytest.raises(ToolNotAllowedError):
        assert_request_allowed({"jsonrpc": "2.0", "id": 1, "method": method})


async def test_call_allowed_tool_json(mcp, oauth, session, mock_state):
    await sign_in(oauth, session)
    data = await mcp.call_tool("get_realtime_data", {"powerStationId": "station-abc123"})
    assert data["essSoc"] == 73
    assert mock_state.tools_called == ["get_realtime_data"]
    methods = [m.get("method") for m in mock_state.mcp_requests]
    assert methods[:2] == ["initialize", "notifications/initialized"]


async def test_call_allowed_tool_sse(mcp, oauth, session, mock_state):
    mock_state.use_sse = True
    await sign_in(oauth, session)
    data = await mcp.call_tool("list_bills", {})
    assert data == {"bills": []}


async def test_401_refreshes_token_and_retries(mcp, oauth, session, mock_state):
    await sign_in(oauth, session)
    await mcp.call_tool("list_bills", {})
    mock_state.access_tokens.clear()
    data = await mcp.call_tool("list_bills", {})
    assert data == {"bills": []}
    assert mock_state.token_requests[-1]["grant_type"] == "refresh_token"


async def test_expired_session_reinitializes(mcp, oauth, session, mock_state):
    await sign_in(oauth, session)
    await mcp.call_tool("list_bills", {})
    mock_state.drop_sessions = True
    assert await mcp.call_tool("list_bills", {}) == {"bills": []}
    assert [m.get("method") for m in mock_state.mcp_requests].count("initialize") == 2


async def test_tool_error_is_raised(mcp, oauth, session, mock_state):
    await sign_in(oauth, session)
    mock_state.tool_results.pop("list_bills")
    with pytest.raises(McpToolError):
        await mcp.call_tool("list_bills", {})


def test_decode_prefers_structured_content():
    assert decode_tool_result({"structuredContent": {"a": 1}, "content": [{"type": "text", "text": "{}"}]}) == {"a": 1}
    assert decode_tool_result({"content": [{"type": "text", "text": "plain words"}]}) == "plain words"


def test_parse_sse_multiple_events():
    body = (
        'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
        'data: {"jsonrpc":"2.0","id":3,\ndata: "result":{}}\n\n'
    )
    messages = parse_sse(body)
    assert messages[-1] == {"jsonrpc": "2.0", "id": 3, "result": {}}
