from __future__ import annotations

import json

import pytest

from highflow_vpp.entities import GROUPS, SENSORS, discovery_payload, discovery_topic, group_payload, state_topic
from highflow_vpp.mqtt_bridge import MqttPublisher, MqttSettings

from .mock_servers import SENSITIVE

BY_KEY = {s.key: s for s in SENSORS}


def payload(key: str) -> dict:
    return discovery_payload(BY_KEY[key])


def test_unique_ids_and_entity_ids_are_unique():
    assert len({s.key for s in SENSORS}) == len(SENSORS)
    ids = [discovery_payload(s)["default_entity_id"] for s in SENSORS]
    assert len(set(ids)) == len(ids)
    assert all(i.startswith("sensor.highflow_") for i in ids)


@pytest.mark.parametrize(
    "key",
    [
        "grid_import_total",
        "grid_export_total",
        "solar_total",
        "home_total",
        "battery_charge_total",
        "battery_discharge_total",
        "grid_import_today",
        "grid_export_today",
        "solar_today",
        "home_today",
    ],
)
def test_energy_dashboard_totals(key):
    p = payload(key)
    assert p["device_class"] == "energy"
    assert p["state_class"] == "total_increasing"
    assert p["unit_of_measurement"] == "kWh"


@pytest.mark.parametrize("key", ["solar_power", "home_power", "battery_power", "grid_power", "grid_to_home_power"])
def test_power_sensors(key):
    p = payload(key)
    assert (p["device_class"], p["state_class"], p["unit_of_measurement"]) == ("power", "measurement", "W")


def test_month_import_has_no_state_class():
    # It drops at midnight until yesterday's summary is written; total_increasing would call that a reset.
    assert "state_class" not in payload("month_grid_import")
    assert payload("month_grid_import")["device_class"] == "energy"


def test_battery_and_money_and_timestamps():
    assert payload("battery_soc")["device_class"] == "battery"
    assert payload("battery_soc")["unit_of_measurement"] == "%"
    assert payload("battery_soh")["unit_of_measurement"] == "%"
    bill = payload("latest_bill_amount")
    assert (bill["device_class"], bill["unit_of_measurement"]) == ("monetary", "AUD")
    assert "state_class" not in bill
    assert payload("last_update")["device_class"] == "timestamp"
    assert payload("last_update")["entity_category"] == "diagnostic"
    assert payload("aemo_price_kwh")["unit_of_measurement"] == "AUD/kWh"
    assert payload("allowance")["unit_of_measurement"] == "kWh"
    assert payload("forecast_solar_today")["unit_of_measurement"] == "kWh"


def test_common_fields_and_names():
    names = set()
    for sensor in SENSORS:
        p = discovery_payload(sensor)
        assert p["unique_id"] == f"highflow_vpp_{sensor.key}"
        assert p["device"]["identifiers"] == ["highflow_vpp"]
        assert p["device"]["name"] == "HighFlow VPP"
        assert p["availability_topic"] == "highflow_vpp/availability"
        assert p["state_topic"] == state_topic(sensor.group)
        assert p["value_template"] == "{{ value_json.%s }}" % sensor.key
        assert not p["name"].lower().startswith("highflow")
        names.add(p["name"])
        assert discovery_topic(sensor) == f"homeassistant/sensor/highflow_vpp/{sensor.key}/config"
    assert "Grid Import Total" in names
    assert payload("grid_import_total")["default_entity_id"] == "sensor.highflow_grid_import_total"


def test_discovery_payloads_contain_nothing_sensitive():
    publisher = MqttPublisher(MqttSettings(host="localhost"))
    blob = json.dumps(publisher.discovery_messages()).lower()
    for word in ("serial", "nmi", "address", "premise", "token", "station-abc123"):
        assert word not in blob


def test_group_payload_drops_unknown_keys():
    values = {"latest_bill_amount": 1.0, "address": SENSITIVE["address"], "nmi": SENSITIVE["nmi"]}
    out = group_payload("bills", values)
    assert out == {"latest_bill_amount": 1.0, "latest_bill_due": None, "latest_bill_month": None}


def test_publisher_queues_state_and_availability():
    publisher = MqttPublisher(MqttSettings(host="localhost"), discovery_prefix="custom/")
    assert publisher.discovery_messages()[0][0].startswith("custom/sensor/highflow_vpp/")
    publisher.publish_state("bills", {"latest_bill_amount": None, "address": "x"})
    publisher.set_available(True)
    publisher.set_available(True)
    items = [publisher._queue.get_nowait() for _ in range(publisher._queue.qsize())]
    assert items[0][0] == "highflow_vpp/bills/state"
    assert json.loads(items[0][1]) == {"latest_bill_amount": None, "latest_bill_due": None, "latest_bill_month": None}
    assert items[1] == ("highflow_vpp/availability", "online", True)
    assert len(items) == 2


def test_every_group_has_sensors():
    assert set(GROUPS) == {"realtime", "summary", "plan", "bills", "forecast", "prices", "status"}
