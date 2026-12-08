"""Polling loops: realtime telemetry (fast) and summary/plan/bills/forecast/prices (slow)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from . import extract
from .config import Options
from .mcp_client import InsufficientScope, McpAuthError, McpClient
from .oauth import OAuthManager, ReauthRequired
from .redact import redact

_LOGGER = logging.getLogger(__name__)

MAX_BACKOFF = 15 * 60


class StatePublisher(Protocol):
    def publish_state(self, group: str, values: dict[str, Any]) -> None: ...

    def set_available(self, available: bool) -> None: ...


@dataclass
class PollStatus:
    station_selected: bool = False
    station_count: int | None = None
    station_note: str | None = None
    last_realtime_ok: float | None = None
    last_slow_ok: float | None = None
    last_error: str | None = None
    last_error_at: float | None = None
    realtime_failures: int = 0
    slow_failures: int = 0
    next_realtime_at: float | None = None
    next_slow_at: float | None = None
    slow_warnings: list[str] | None = None

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def backoff_delay(base: float, failures: int, cap: float = MAX_BACKOFF) -> float:
    if failures <= 0:
        return base
    return min(cap, max(base, 30.0) * (2 ** min(failures, 10)))


def _short_error(err: BaseException) -> str:
    return redact(f"{type(err).__name__}: {err}")[:300]


class Poller:
    def __init__(
        self,
        options: Options,
        oauth: OAuthManager,
        mcp: McpClient,
        publisher: StatePublisher,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.options = options
        self.oauth = oauth
        self.mcp = mcp
        self.publisher = publisher
        self.status = PollStatus()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._station_id: str | None = None
        self._today_import_kwh: float | None = None
        self._summary_raw: Any = None
        self._plan_raw: Any = None
        self._have_summary = False
        self._have_plan = False
        self._wakes = {"realtime": asyncio.Event(), "slow": asyncio.Event()}

    def wake(self) -> None:
        """Poll right away (e.g. just after sign-in)."""
        for event in self._wakes.values():
            event.set()

    def _publish_derived(self) -> None:
        """Summary and plan states depend on today's grid import, which changes every realtime poll."""
        now = self._clock()
        month_import = None
        if self._have_summary:
            summary = extract.summary_state(self._summary_raw, now, self._today_import_kwh)
            month_import = summary.get("month_grid_import")
            self.publisher.publish_state("summary", summary)
        if self._have_plan:
            self.publisher.publish_state("plan", extract.plan_state(self._plan_raw, month_import))

    def _record_error(self, err: BaseException) -> None:
        self.status.last_error = _short_error(err)
        self.status.last_error_at = time.time()
        _LOGGER.warning("Poll failed: %s", self.status.last_error)

    async def _handle_auth_error(self, err: BaseException) -> None:
        if isinstance(err, InsufficientScope):
            self.oauth.escalate_scope("insufficient_scope from the MCP server")
        self.oauth.sign_out()
        self.mcp.reset()
        self._station_id = None
        self.status.station_selected = False
        self.publisher.set_available(False)
        self._publish_bridge_status("signed_out")

    def _publish_bridge_status(self, state: str) -> None:
        last_ok = datetime.fromtimestamp(self.status.last_realtime_ok, UTC) if self.status.last_realtime_ok else None
        self.publisher.publish_state(
            "status",
            {"bridge_status": state, "last_update": extract.iso(last_ok) if last_ok else None},
        )

    async def ensure_station(self) -> str:
        if self._station_id:
            return self._station_id
        data = await self.mcp.call_tool("list_power_stations", {})
        station_id, count, problem = extract.select_station(data, self.options.power_station_id.strip())
        self.status.station_count = count
        self.status.station_note = problem
        if not station_id:
            raise RuntimeError(problem or "No power station available")
        self._station_id = station_id
        self.status.station_selected = True
        return station_id

    async def poll_realtime(self) -> None:
        station = await self.ensure_station()
        data = await self.mcp.call_tool("get_realtime_data", {"powerStationId": station})
        state = extract.realtime_state(data)
        self._today_import_kwh = state.get("grid_import_today")
        self.publisher.publish_state("realtime", state)
        self._publish_derived()
        self.status.last_realtime_ok = time.time()
        self.publisher.set_available(True)
        self._publish_bridge_status("ok")

    async def poll_slow(self) -> None:
        station = await self.ensure_station()
        now = self._clock()
        warnings: list[str] = []
        successes = 0
        errors: list[BaseException] = []

        async def run(label: str, coro_factory: Callable[[], Any]) -> None:
            nonlocal successes
            try:
                await coro_factory()
                successes += 1
            except (ReauthRequired, McpAuthError, InsufficientScope):
                raise
            except Exception as err:  # noqa: BLE001 - one failing tool must not stop the others
                errors.append(err)
                warnings.append(f"{label}: {_short_error(err)}")

        async def summary() -> None:
            local_day = now.astimezone(extract.zone(None)).day
            data = await self.mcp.call_tool(
                "get_energy_summary", {"powerStationId": station, "days": max(2, min(local_day, 31))}
            )
            self._summary_raw, self._have_summary = data, True

        async def plan() -> None:
            self._plan_raw = await self.mcp.call_tool("get_plan_status", {"powerStationId": station})
            self._have_plan = True

        async def bills() -> None:
            data = await self.mcp.call_tool("list_bills", {})
            self.publisher.publish_state("bills", extract.bills_state(data))

        async def forecast() -> None:
            data = await self.mcp.call_tool("get_energy_forecast", {"powerStationId": station})
            self.publisher.publish_state("forecast", extract.forecast_state(data, now))

        async def prices() -> None:
            data = await self.mcp.call_tool("get_aemo_prices", {"powerStationId": station})
            self.publisher.publish_state("prices", extract.prices_state(data, now))

        for label, factory in (
            ("summary", summary),
            ("plan", plan),
            ("bills", bills),
            ("forecast", forecast),
            ("prices", prices),
        ):
            await run(label, factory)

        self._publish_derived()
        self.status.slow_warnings = warnings or None
        if successes == 0 and errors:
            raise errors[0]
        self.status.last_slow_ok = time.time()

    async def _loop(self, name: str, poll: Callable[[], Any], base_interval: float) -> None:
        failures = 0
        while True:
            await self.oauth.signed_in.wait()
            try:
                await poll()
                failures = 0
            except (ReauthRequired, McpAuthError, InsufficientScope) as err:
                self._record_error(err)
                await self._handle_auth_error(err)
                failures = 0
                continue
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - keep polling whatever goes wrong
                failures += 1
                self._record_error(err)
                if name == "realtime" and failures >= 3:
                    self.publisher.set_available(False)
                    self._publish_bridge_status("error")
            setattr(self.status, f"{name}_failures", failures)
            delay = backoff_delay(base_interval, failures)
            setattr(self.status, f"next_{name}_at", time.time() + delay)
            try:
                await asyncio.wait_for(self._wakes[name].wait(), timeout=delay)
            except TimeoutError:
                pass
            self._wakes[name].clear()

    async def run(self) -> None:
        await asyncio.gather(
            self._loop("realtime", self.poll_realtime, self.options.realtime_seconds),
            self._loop("slow", self.poll_slow, self.options.slow_seconds),
        )
