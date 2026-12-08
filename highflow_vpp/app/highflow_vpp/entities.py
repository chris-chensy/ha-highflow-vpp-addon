"""Sensor definitions and MQTT discovery payloads."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import __version__
from .const import BASE_TOPIC, DEVICE_ID, DEVICE_NAME


@dataclass(frozen=True)
class Sensor:
    key: str
    name: str
    group: str
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = None
    icon: str | None = None
    precision: int | None = None
    diagnostic: bool = False
    enabled: bool = True


def _power(key: str, name: str, icon: str | None = None, enabled: bool = True) -> Sensor:
    return Sensor(key, name, "realtime", "W", "power", "measurement", icon, 0, enabled=enabled)


def _energy(key: str, name: str, group: str, state_class: str | None, icon: str | None = None) -> Sensor:
    return Sensor(key, name, group, "kWh", "energy", state_class, icon, 2)


SENSORS: tuple[Sensor, ...] = (
    _power("solar_power", "Solar Power", "mdi:solar-power"),
    _power("home_power", "Home Power", "mdi:home-lightning-bolt"),
    _power("battery_power", "Battery Power", "mdi:home-battery"),
    _power("battery_charge_power", "Battery Charging Power", "mdi:battery-arrow-up"),
    _power("battery_discharge_power", "Battery Discharging Power", "mdi:battery-arrow-down"),
    _power("grid_power", "Grid Power", "mdi:transmission-tower"),
    _power("grid_phase_a_power", "Grid Phase A Power", "mdi:transmission-tower", enabled=False),
    _power("grid_phase_b_power", "Grid Phase B Power", "mdi:transmission-tower", enabled=False),
    _power("grid_phase_c_power", "Grid Phase C Power", "mdi:transmission-tower", enabled=False),
    _power("solar_to_home_power", "Solar to Home Power", "mdi:solar-power"),
    _power("solar_to_battery_power", "Solar to Battery Power", "mdi:solar-power"),
    _power("solar_to_grid_power", "Solar to Grid Power", "mdi:solar-power"),
    _power("battery_to_home_power", "Battery to Home Power", "mdi:home-battery"),
    _power("battery_to_grid_power", "Battery to Grid Power", "mdi:home-battery"),
    _power("grid_to_home_power", "Grid to Home Power", "mdi:transmission-tower-import"),
    _power("grid_to_battery_power", "Grid to Battery Power", "mdi:transmission-tower-import"),
    Sensor("battery_soc", "Battery SOC", "realtime", "%", "battery", "measurement", None, 0),
    Sensor("battery_soh", "Battery SOH", "realtime", "%", None, "measurement", "mdi:battery-heart-variant", 0),
    Sensor("battery_voltage", "Battery Voltage", "realtime", "V", "voltage", "measurement", None, 2, True),
    Sensor("battery_current", "Battery Current", "realtime", "A", "current", "measurement", None, 2, True),
    Sensor("battery_temperature", "Battery Temperature", "realtime", "°C", "temperature", "measurement", None, 1, True),
    Sensor(
        "inverter_temperature", "Inverter Temperature", "realtime", "°C", "temperature", "measurement", None, 1, True
    ),
    Sensor("grid_frequency", "Grid Frequency", "realtime", "Hz", "frequency", "measurement", None, 2, True),
    Sensor("self_sufficiency", "Self Sufficiency", "realtime", "%", None, "measurement", "mdi:leaf", 0),
    Sensor("system_status", "System Status", "realtime", icon="mdi:information-outline", diagnostic=True),
    _energy("solar_today", "Solar Energy Today", "realtime", "total_increasing", "mdi:solar-power"),
    _energy("home_today", "Home Energy Today", "realtime", "total_increasing", "mdi:home-lightning-bolt"),
    _energy("grid_import_today", "Grid Import Today", "realtime", "total_increasing", "mdi:transmission-tower-import"),
    _energy("grid_export_today", "Grid Export Today", "realtime", "total_increasing", "mdi:transmission-tower-export"),
    _energy("battery_charge_today", "Battery Charged Today", "realtime", "total_increasing", "mdi:battery-arrow-up"),
    _energy(
        "battery_discharge_today", "Battery Discharged Today", "realtime", "total_increasing", "mdi:battery-arrow-down"
    ),
    _energy("solar_total", "Solar Energy Total", "realtime", "total_increasing", "mdi:solar-power"),
    _energy("home_total", "Home Energy Total", "realtime", "total_increasing", "mdi:home-lightning-bolt"),
    _energy("grid_import_total", "Grid Import Total", "realtime", "total_increasing", "mdi:transmission-tower-import"),
    _energy("grid_export_total", "Grid Export Total", "realtime", "total_increasing", "mdi:transmission-tower-export"),
    _energy("battery_charge_total", "Battery Charged Total", "realtime", "total_increasing", "mdi:battery-arrow-up"),
    _energy(
        "battery_discharge_total", "Battery Discharged Total", "realtime", "total_increasing", "mdi:battery-arrow-down"
    ),
    Sensor("data_timestamp", "Data Timestamp", "realtime", device_class="timestamp", diagnostic=True),
    _energy("yesterday_solar", "Solar Energy Yesterday", "summary", None, "mdi:solar-power"),
    _energy("yesterday_home", "Home Energy Yesterday", "summary", None, "mdi:home-lightning-bolt"),
    _energy("yesterday_grid_import", "Grid Import Yesterday", "summary", None, "mdi:transmission-tower-import"),
    _energy("yesterday_grid_export", "Grid Export Yesterday", "summary", None, "mdi:transmission-tower-export"),
    # No state class: it can dip around midnight until HighFlow writes yesterday's summary,
    # which total_increasing would misread as a meter reset.
    _energy("month_grid_import", "Grid Import This Month", "summary", None, "mdi:calendar-month"),
    Sensor("plan_name", "Energy Plan", "plan", icon="mdi:file-document-outline"),
    Sensor("plan_status", "Energy Plan Status", "plan", icon="mdi:file-document-check-outline"),
    Sensor("current_vpp", "Current VPP", "plan", icon="mdi:lightning-bolt-circle"),
    _energy("allowance", "Monthly Allowance", "plan", None, "mdi:gift-outline"),
    Sensor("allowance_value", "Monthly Allowance Value", "plan", "AUD", "monetary", None, "mdi:cash", 2),
    _energy("allowance_used", "Allowance Used", "plan", None, "mdi:gift-open-outline"),
    _energy("allowance_remaining", "Allowance Remaining", "plan", None, "mdi:gift-outline"),
    Sensor("latest_bill_amount", "Latest Bill Amount", "bills", "AUD", "monetary", None, "mdi:receipt-text", 2),
    Sensor("latest_bill_month", "Latest Bill Month", "bills", icon="mdi:calendar"),
    Sensor("latest_bill_due", "Latest Bill Due Date", "bills", device_class="date"),
    _energy("forecast_solar_today", "Forecast Solar Today", "forecast", None, "mdi:solar-power-variant"),
    _energy("forecast_usage_today", "Forecast Usage Today", "forecast", None, "mdi:home-lightning-bolt-outline"),
    _energy("forecast_solar_24h", "Forecast Solar Next 24h", "forecast", None, "mdi:solar-power-variant"),
    _energy("forecast_usage_24h", "Forecast Usage Next 24h", "forecast", None, "mdi:home-lightning-bolt-outline"),
    Sensor("aemo_price", "AEMO Price", "prices", "AUD/MWh", None, "measurement", "mdi:currency-usd", 2),
    Sensor("aemo_price_kwh", "AEMO Price per kWh", "prices", "AUD/kWh", None, "measurement", "mdi:currency-usd", 4),
    Sensor("aemo_forecast_price", "AEMO Forecast Price", "prices", "AUD/MWh", None, "measurement", "mdi:chart-line", 2),
    Sensor("last_update", "Last Update", "status", device_class="timestamp", diagnostic=True),
    Sensor("bridge_status", "Bridge Status", "status", icon="mdi:bridge", diagnostic=True),
)

GROUPS: tuple[str, ...] = tuple(dict.fromkeys(s.group for s in SENSORS))


def availability_topic(base: str = BASE_TOPIC) -> str:
    return f"{base}/availability"


def state_topic(group: str, base: str = BASE_TOPIC) -> str:
    return f"{base}/{group}/state"


def device_info() -> dict[str, Any]:
    return {
        "identifiers": [DEVICE_ID],
        "name": DEVICE_NAME,
        "manufacturer": "HighFlow Energy",
        "model": "MyVPP (read-only MCP bridge)",
        "sw_version": __version__,
    }


def discovery_topic(sensor: Sensor, prefix: str = "homeassistant") -> str:
    return f"{prefix}/sensor/{DEVICE_ID}/{sensor.key}/config"


def discovery_payload(sensor: Sensor, base: str = BASE_TOPIC) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": sensor.name,
        "unique_id": f"{DEVICE_ID}_{sensor.key}",
        "default_entity_id": f"sensor.highflow_{sensor.key}",
        "state_topic": state_topic(sensor.group, base),
        "value_template": "{{ value_json.%s }}" % sensor.key,
        "availability_topic": availability_topic(base),
        "payload_available": "online",
        "payload_not_available": "offline",
        "device": device_info(),
        "origin": {
            "name": "HighFlow VPP add-on",
            "sw_version": __version__,
            "support_url": "https://github.com/chris-chensy/ha-highflow-vpp-addon",
        },
    }
    if sensor.unit:
        payload["unit_of_measurement"] = sensor.unit
    if sensor.device_class:
        payload["device_class"] = sensor.device_class
    if sensor.state_class:
        payload["state_class"] = sensor.state_class
    if sensor.icon:
        payload["icon"] = sensor.icon
    if sensor.precision is not None:
        payload["suggested_display_precision"] = sensor.precision
    if sensor.diagnostic:
        payload["entity_category"] = "diagnostic"
    if not sensor.enabled:
        payload["enabled_by_default"] = False
    return payload


def group_payload(group: str, values: dict[str, Any]) -> dict[str, Any]:
    """Only keys that belong to a declared sensor of this group make it onto MQTT."""
    allowed = {s.key for s in SENSORS if s.group == group}
    return {key: values.get(key) for key in sorted(allowed)}
