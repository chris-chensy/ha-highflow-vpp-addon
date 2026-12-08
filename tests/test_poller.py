from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from highflow_vpp.config import Options
from highflow_vpp.poller import Poller, backoff_delay
from highflow_vpp.safety import ALLOWED_TOOLS

from .conftest import sign_in
from .mock_servers import SENSITIVE, STATION_ID

NOW = datetime(2026, 12, 8, 12, 30, tzinfo=UTC)


class FakePublisher:
    def __init__(self) -> None:
        self.states: dict[str, dict] = {}
        self.available: list[bool] = []

    def publish_state(self, group, values):
        self.states[group] = dict(values)

    def set_available(self, available):
        self.available.append(available)


@pytest.fixture
def publisher():
    return FakePublisher()


@pytest.fixture
def poller(tmp_path, oauth, mcp, publisher):
    return Poller(Options(data_dir=tmp_path), oauth, mcp, publisher, clock=lambda: NOW)


async def test_realtime_and_slow_poll_end_to_end(poller, oauth, session, mock_state, publisher):
    await sign_in(oauth, session)
    await poller.poll_realtime()
    await poller.poll_slow()

    rt = publisher.states["realtime"]
    assert rt["grid_import_total"] == 424.71
    assert rt["battery_soc"] == 73
    assert publisher.available[-1] is True
    assert publisher.states["status"]["bridge_status"] == "ok"
    assert publisher.states["status"]["last_update"]

    assert set(publisher.states["plan"].values()) == {None}
    assert set(publisher.states["bills"].values()) == {None}
    assert set(publisher.states["forecast"].values()) == {None}
    assert publisher.states["prices"]["aemo_price"] == 92.25
    assert publisher.states["summary"]["month_grid_import"] == round(10 + 29.6 + 4.64, 3)
    assert poller.status.last_slow_ok and poller.status.slow_warnings is None

    assert set(mock_state.tools_called) <= ALLOWED_TOOLS
    calls = [m["params"] for m in mock_state.mcp_requests if m.get("method") == "tools/call"]
    assert all(
        c["arguments"].get("powerStationId") == STATION_ID
        for c in calls
        if c["name"] != "list_bills" and c["name"] != "list_power_stations"
    )
    assert mock_state.tools_called.count("list_power_stations") == 1

    blob = json.dumps(publisher.states)
    for value in SENSITIVE.values():
        assert value not in blob
    assert STATION_ID not in blob


async def test_allowance_updates_with_realtime(poller, oauth, session, mock_state, publisher):
    mock_state.tool_results["get_plan_status"] = {
        "plans": [
            {"plan": {"name": "Zero Bill"}, "enrollment": {"status": "active", "allowance": {"allowanceKwh": 100}}}
        ],
        "currentVpp": None,
    }
    await sign_in(oauth, session)
    await poller.poll_slow()
    await poller.poll_realtime()
    plan = publisher.states["plan"]
    assert plan["allowance_used"] == round(10 + 29.6 + 4.64, 3)
    assert plan["allowance_remaining"] == round(100 - (10 + 29.6 + 4.64), 3)


async def test_one_failing_slow_tool_does_not_block_others(poller, oauth, session, mock_state, publisher):
    mock_state.tool_results.pop("get_aemo_prices")
    await sign_in(oauth, session)
    await poller.poll_slow()
    assert "bills" in publisher.states
    assert "prices" not in publisher.states
    assert poller.status.slow_warnings and "prices" in poller.status.slow_warnings[0]


async def test_configured_station_is_used(tmp_path, oauth, mcp, publisher, session, mock_state):
    poller = Poller(Options(data_dir=tmp_path, power_station_id=STATION_ID), oauth, mcp, publisher, clock=lambda: NOW)
    await sign_in(oauth, session)
    await poller.poll_realtime()
    assert poller.status.station_selected


async def test_auth_failure_signs_out_and_marks_unavailable(poller, oauth, session, mock_state, publisher):
    await sign_in(oauth, session)
    mock_state.access_tokens.clear()
    mock_state.refresh_tokens.clear()
    from highflow_vpp.oauth import ReauthRequired

    with pytest.raises(ReauthRequired):
        await poller.poll_realtime()
    await poller._handle_auth_error(ReauthRequired("x"))
    assert not oauth.signed_in.is_set()
    assert publisher.available[-1] is False
    assert publisher.states["status"]["bridge_status"] == "signed_out"


def test_backoff_grows_and_caps():
    assert backoff_delay(60, 0) == 60
    assert backoff_delay(60, 1) == 120
    assert backoff_delay(60, 3) == 480
    assert backoff_delay(60, 20) == 900
    assert backoff_delay(900, 2) == 900
