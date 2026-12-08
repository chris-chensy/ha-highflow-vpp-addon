"""Turn MCP tool responses into flat, non-sensitive sensor states.

Only fields that are explicitly picked here are ever published. Addresses, contact
details, serials, NMIs and station ids are never copied.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TZ = "Australia/Sydney"


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def _kwh(wh: Any) -> float | None:
    value = _num(wh)
    return round(value / 1000.0, 3) if value is not None else None


def _round(value: Any, digits: int = 3) -> float | None:
    number = _num(value)
    return round(number, digits) if number is not None else None


def _text(value: Any, limit: int = 120) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat(timespec="seconds") if value else None


def zone(name: Any) -> ZoneInfo:
    try:
        return ZoneInfo(str(name)) if name else ZoneInfo(DEFAULT_TZ)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TZ)


def select_station(data: Any, configured: str = "") -> tuple[str | None, int, str | None]:
    """Return (station_id, station_count, problem)."""
    stations = data.get("powerStations") if isinstance(data, dict) else data
    if not isinstance(stations, list):
        stations = []
    ids = [str(s.get("id")) for s in stations if isinstance(s, dict) and s.get("id")]
    if configured:
        if ids and configured not in ids:
            return None, len(ids), "The configured power_station_id is not on this HighFlow account"
        return configured, len(ids), None
    if not ids:
        return None, 0, "No power station found on this HighFlow account"
    if len(ids) > 1:
        return (
            ids[0],
            len(ids),
            (f"{len(ids)} power stations found; using the first. Set power_station_id to choose another."),
        )
    return ids[0], 1, None


def realtime_state(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    derived = data.get("derived") if isinstance(data.get("derived"), dict) else {}
    flow = derived.get("energyFlow") if isinstance(derived.get("energyFlow"), dict) else {}
    self_consumption = derived.get("selfConsumption") if isinstance(derived.get("selfConsumption"), dict) else {}
    ess_power = _num(data.get("essActivePower"))
    timestamp = parse_time(data.get("timestamp"))
    return {
        "data_timestamp": iso(timestamp),
        "solar_power": _num(data.get("pvActivePower")),
        "home_power": _num(data.get("loadActivePower")),
        "battery_power": ess_power,
        "battery_charge_power": max(ess_power, 0.0) if ess_power is not None else None,
        "battery_discharge_power": max(-ess_power, 0.0) if ess_power is not None else None,
        "grid_power": _num(data.get("gridActivePower")),
        "grid_phase_a_power": _num(data.get("gridPhaseAPower")),
        "grid_phase_b_power": _num(data.get("gridPhaseBPower")),
        "grid_phase_c_power": _num(data.get("gridPhaseCPower")),
        "solar_to_home_power": _num(flow.get("pvToLoad")),
        "solar_to_battery_power": _num(flow.get("pvToBattery")),
        "solar_to_grid_power": _num(flow.get("pvToGrid")),
        "battery_to_home_power": _num(flow.get("batteryToLoad")),
        "battery_to_grid_power": _num(flow.get("batteryToGrid")),
        "grid_to_home_power": _num(flow.get("gridToLoad")),
        "grid_to_battery_power": _num(flow.get("gridToBattery")),
        "battery_soc": _num(data.get("essSoc")),
        "battery_soh": _num(data.get("essSoh")),
        "battery_voltage": _round(data.get("essVoltage"), 2),
        "battery_current": _round(data.get("essCurrent"), 2),
        "battery_temperature": _round(data.get("batteryTemperature"), 1),
        "inverter_temperature": _round(data.get("inverterTemperature"), 1),
        "grid_frequency": _round(data.get("gridFrequency"), 2),
        "self_sufficiency": _num(self_consumption.get("instantaneousSufficiency")),
        "system_status": _text(data.get("systemStatus"), 32),
        "solar_today": _kwh(data.get("pvDailyEnergy")),
        "home_today": _kwh(data.get("loadDailyEnergy")),
        "grid_import_today": _kwh(data.get("gridDailyImportEnergy")),
        "grid_export_today": _kwh(data.get("gridDailyExportEnergy")),
        "battery_charge_today": _kwh(data.get("essDailyChargeEnergy")),
        "battery_discharge_today": _kwh(data.get("essDailyDischargeEnergy")),
        "solar_total": _kwh(data.get("pvTotalEnergy")),
        "home_total": _kwh(data.get("loadTotalEnergy")),
        "grid_import_total": _kwh(data.get("gridImportEnergyTotal")),
        "grid_export_total": _kwh(data.get("gridExportEnergyTotal")),
        "battery_charge_total": _kwh(data.get("essTotalChargeEnergy")),
        "battery_discharge_total": _kwh(data.get("essTotalDischargeEnergy")),
    }


def summary_state(data: Any, now: datetime, today_grid_import_kwh: float | None = None) -> dict[str, Any]:
    """Yesterday's totals and the month-to-date grid import from get_energy_summary."""
    state: dict[str, Any] = {
        "yesterday_solar": None,
        "yesterday_home": None,
        "yesterday_grid_import": None,
        "yesterday_grid_export": None,
        "month_grid_import": None,
    }
    if not isinstance(data, dict):
        return state
    tz = zone(data.get("timezone"))
    local_now = now.astimezone(tz)
    today = local_now.date()
    yesterday = date.fromordinal(today.toordinal() - 1)
    month_total = 0.0
    month_seen = False
    for record in data.get("records") or []:
        if not isinstance(record, dict):
            continue
        start = parse_time(record.get("periodStart"))
        if not start:
            continue
        day = start.astimezone(tz).date()
        if day == yesterday:
            state["yesterday_solar"] = _kwh(record.get("solarGenerated"))
            state["yesterday_home"] = _kwh(record.get("homeUsed"))
            state["yesterday_grid_import"] = _kwh(record.get("gridImported"))
            state["yesterday_grid_export"] = _kwh(record.get("gridExported"))
        if day.year == today.year and day.month == today.month and day != today:
            imported = _num(record.get("gridImported"))
            if imported is not None:
                month_total += imported / 1000.0
                month_seen = True
    if today_grid_import_kwh is not None:
        month_total += today_grid_import_kwh
        month_seen = True
    if month_seen:
        state["month_grid_import"] = round(month_total, 3)
    return state


def plan_state(data: Any, month_grid_import_kwh: float | None = None) -> dict[str, Any]:
    state: dict[str, Any] = {
        "plan_name": None,
        "plan_status": None,
        "current_vpp": None,
        "allowance": None,
        "allowance_value": None,
        "allowance_used": None,
        "allowance_remaining": None,
    }
    if not isinstance(data, dict):
        return state
    vpp = data.get("currentVpp")
    if isinstance(vpp, dict):
        state["current_vpp"] = _text(vpp.get("name"))
    plans = [p for p in data.get("plans") or [] if isinstance(p, dict)]
    if not plans:
        return state
    chosen = next(
        (p for p in plans if isinstance(p.get("enrollment"), dict) and p["enrollment"].get("status") == "active"),
        plans[0],
    )
    plan = chosen.get("plan") if isinstance(chosen.get("plan"), dict) else {}
    enrollment = chosen.get("enrollment") if isinstance(chosen.get("enrollment"), dict) else {}
    allowance = enrollment.get("allowance") if isinstance(enrollment.get("allowance"), dict) else {}
    state["plan_name"] = _text(plan.get("name"))
    state["plan_status"] = _text(enrollment.get("status"), 32)
    allowance_kwh = _num(allowance.get("allowanceKwh"))
    state["allowance"] = _round(allowance_kwh)
    state["allowance_value"] = _round(allowance.get("allowanceAmountAud"), 2)
    if allowance_kwh is not None and month_grid_import_kwh is not None:
        state["allowance_used"] = round(month_grid_import_kwh, 3)
        state["allowance_remaining"] = round(max(allowance_kwh - month_grid_import_kwh, 0.0), 3)
    return state


def bills_state(data: Any) -> dict[str, Any]:
    state: dict[str, Any] = {"latest_bill_amount": None, "latest_bill_month": None, "latest_bill_due": None}
    bills = data.get("bills") if isinstance(data, dict) else data
    if not isinstance(bills, list):
        return state
    bills = [b for b in bills if isinstance(b, dict)]
    if not bills:
        return state
    latest = bills[0]
    state["latest_bill_amount"] = _round(latest.get("amount"), 2)
    state["latest_bill_month"] = _text(latest.get("billMonth"), 7)
    for key in ("dueDate", "due_date", "dueOn"):
        due = latest.get(key)
        if isinstance(due, str) and len(due) >= 10:
            try:
                state["latest_bill_due"] = date.fromisoformat(due[:10]).isoformat()
            except ValueError:
                pass
            break
    return state


def _day_total(forecast: dict[str, Any], day: date, tz: ZoneInfo) -> float | None:
    by_day = forecast.get("totalByLocalDay")
    key = day.isoformat()
    if isinstance(by_day, dict):
        value = by_day.get(key)
        if isinstance(value, dict):
            value = next((value[k] for k in ("totalMedianKwh", "medianKwh", "kwh", "total") if k in value), None)
        if _num(value) is not None:
            return round(_num(value), 3)
    if isinstance(by_day, list):
        for entry in by_day:
            if not isinstance(entry, dict):
                continue
            if any(str(entry.get(k, ""))[:10] == key for k in ("date", "localDate", "day")):
                for k in ("totalMedianKwh", "medianKwh", "kwh", "total"):
                    if _num(entry.get(k)) is not None:
                        return round(_num(entry[k]), 3)
    blocks = forecast.get("blocks")
    if isinstance(blocks, list) and blocks:
        total, seen = 0.0, False
        for block in blocks:
            if not isinstance(block, dict):
                continue
            start = parse_time(block.get("start"))
            value = _num(block.get("kwh"))
            if start and value is not None and start.astimezone(tz).date() == day:
                total += value
                seen = True
        if seen:
            return round(total, 3)
    return None


def forecast_state(data: Any, now: datetime) -> dict[str, Any]:
    state: dict[str, Any] = {
        "forecast_solar_today": None,
        "forecast_usage_today": None,
        "forecast_solar_24h": None,
        "forecast_usage_24h": None,
    }
    if not isinstance(data, dict):
        return state
    tz = zone(data.get("timezone"))
    today = now.astimezone(tz).date()
    for forecast in data.get("forecasts") or []:
        if not isinstance(forecast, dict) or forecast.get("expired"):
            continue
        valid_until = parse_time(forecast.get("validUntil"))
        if valid_until and valid_until < now:
            continue
        name = {"pv": "solar", "usage": "usage"}.get(str(forecast.get("kind")))
        if not name:
            continue
        state[f"forecast_{name}_24h"] = _round(forecast.get("totalMedianKwh"))
        state[f"forecast_{name}_today"] = _day_total(forecast, today, tz)
    return state


def prices_state(data: Any, now: datetime) -> dict[str, Any]:
    state: dict[str, Any] = {"aemo_price": None, "aemo_price_kwh": None, "aemo_forecast_price": None}
    if not isinstance(data, dict):
        return state

    def points(key: str) -> list[tuple[datetime, float]]:
        out = []
        for item in data.get(key) or []:
            if isinstance(item, dict):
                ts, price = parse_time(item.get("timestamp")), _num(item.get("price"))
                if ts and price is not None:
                    out.append((ts, price))
        return sorted(out)

    live = [p for p in points("live5MinLast24Hours") or points("live5MinForDate") if p[0] <= now]
    if live:
        price = live[-1][1]
        state["aemo_price"] = round(price, 2)
        state["aemo_price_kwh"] = round(price / 1000.0, 5)
    upcoming = [p for p in points("forecast30MinCurrentBundle") if p[0] > now]
    if upcoming:
        state["aemo_forecast_price"] = round(upcoming[0][1], 2)
    return state
