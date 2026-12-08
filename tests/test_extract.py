from __future__ import annotations

import json
from datetime import UTC, datetime

from highflow_vpp import extract

from .mock_servers import PRICES, REALTIME, SENSITIVE, SUMMARY

NOW = datetime(2026, 12, 8, 12, 30, tzinfo=UTC)  # 23:30 on 8 Dec in Sydney


def test_realtime_units_and_signs():
    state = extract.realtime_state(REALTIME)
    assert state["solar_power"] == 1200
    assert state["battery_power"] == -541
    assert state["battery_charge_power"] == 0
    assert state["battery_discharge_power"] == 541
    assert state["battery_soc"] == 73
    assert state["grid_import_total"] == 424.71
    assert state["grid_export_total"] == 456.99
    assert state["solar_total"] == 337.83
    assert state["home_total"] == 269.0
    assert state["grid_import_today"] == 4.64
    assert state["battery_charge_total"] is None
    assert state["solar_to_grid_power"] == 666
    assert state["data_timestamp"] == "2026-12-08T12:24:52+00:00"


def test_realtime_tolerates_garbage():
    assert extract.realtime_state(None) == {}
    state = extract.realtime_state({"essSoc": "n/a", "derived": "nope"})
    assert state["battery_soc"] is None


def test_select_station():
    assert extract.select_station({"powerStations": [{"id": "a"}]}) == ("a", 1, None)
    station, count, note = extract.select_station({"powerStations": [{"id": "a"}, {"id": "b"}]})
    assert (station, count) == ("a", 2) and "power_station_id" in note
    assert extract.select_station({"powerStations": [{"id": "a"}, {"id": "b"}]}, "b") == ("b", 2, None)
    assert extract.select_station({"powerStations": []})[0] is None
    assert extract.select_station({"powerStations": [{"id": "a"}]}, "zzz")[0] is None


def test_summary_yesterday_and_month_to_date():
    state = extract.summary_state(SUMMARY, NOW, today_grid_import_kwh=4.64)
    assert state["yesterday_solar"] == 16.35
    assert state["yesterday_grid_import"] == 29.6
    assert state["month_grid_import"] == round(10.0 + 29.6 + 4.64, 3)


def test_empty_plan_is_all_unknown():
    state = extract.plan_state({"plans": [], "currentVpp": None}, month_grid_import_kwh=12.0)
    assert set(state.values()) == {None}
    assert extract.plan_state(None) == state


def test_plan_with_allowance():
    data = {
        "plans": [
            {"plan": {"name": "Offered thing"}, "enrollment": {"status": "offered"}},
            {
                "plan": {"name": "Zero Bill", "energyRetailer": "HighFlow"},
                "enrollment": {
                    "status": "active",
                    "allowance": {"allowanceKwh": 300, "allowanceAmountAud": 99.5, "eligible": True},
                    "premiseAddress": SENSITIVE["address"],
                    "contact": {"name": "Chris", "phone": "0400000000"},
                },
            },
        ],
        "currentVpp": {"name": "HighFlow VPP", "description": "x"},
    }
    state = extract.plan_state(data, month_grid_import_kwh=120.5)
    assert state["plan_name"] == "Zero Bill"
    assert state["plan_status"] == "active"
    assert state["current_vpp"] == "HighFlow VPP"
    assert state["allowance"] == 300
    assert state["allowance_value"] == 99.5
    assert state["allowance_used"] == 120.5
    assert state["allowance_remaining"] == 179.5
    assert SENSITIVE["address"] not in json.dumps(state)
    assert "0400000000" not in json.dumps(state)


def test_empty_bills_are_unknown():
    assert set(extract.bills_state({"bills": []}).values()) == {None}
    assert set(extract.bills_state(None).values()) == {None}


def test_latest_bill():
    data = {
        "bills": [
            {
                "id": "b2",
                "billMonth": "2026-11",
                "issueDate": "2026-11-03",
                "dueDate": "2026-11-17",
                "amount": "-12.40",
                "address": SENSITIVE["address"],
            },
            {"id": "b1", "billMonth": "2026-10", "amount": "0.00"},
        ]
    }
    state = extract.bills_state(data)
    assert state == {"latest_bill_amount": -12.4, "latest_bill_month": "2026-11", "latest_bill_due": "2026-11-17"}


def test_forecast_unavailable_is_unknown():
    data = {"timezone": "Australia/Sydney", "forecasts": [], "unavailable": [{"kind": "pv", "reason": "x"}]}
    assert set(extract.forecast_state(data, NOW).values()) == {None}


def test_forecast_totals():
    data = {
        "timezone": "Australia/Sydney",
        "forecasts": [
            {
                "kind": "pv",
                "expired": False,
                "validUntil": "2026-12-09T12:00:00Z",
                "totalMedianKwh": 30.5,
                "totalByLocalDay": [
                    {"date": "2026-12-08", "totalMedianKwh": 2.0},
                    {"date": "2026-12-09", "totalMedianKwh": 28.5},
                ],
            },
            {
                "kind": "usage",
                "expired": False,
                "validUntil": "2026-12-09T12:00:00Z",
                "totalMedianKwh": 18.0,
                "totalByLocalDay": {"2026-12-08": 1.25, "2026-12-09": 16.75},
            },
            {"kind": "pv", "expired": True, "totalMedianKwh": 999},
        ],
    }
    state = extract.forecast_state(data, NOW)
    assert state == {
        "forecast_solar_today": 2.0,
        "forecast_usage_today": 1.25,
        "forecast_solar_24h": 30.5,
        "forecast_usage_24h": 18.0,
    }


def test_forecast_today_from_blocks():
    data = {
        "timezone": "Australia/Sydney",
        "forecasts": [
            {
                "kind": "pv",
                "totalMedianKwh": 1.0,
                "blocks": [
                    {"start": "2026-12-08T12:30:00Z", "kwh": 0.25},
                    {"start": "2026-12-08T12:45:00Z", "kwh": 0.25},
                    {"start": "2026-12-08T13:00:00Z", "kwh": 0.5},
                ],
            }
        ],
    }
    assert extract.forecast_state(data, NOW)["forecast_solar_today"] == 0.5


def test_prices():
    state = extract.prices_state(PRICES, NOW)
    assert state == {"aemo_price": 92.25, "aemo_price_kwh": 0.09225, "aemo_forecast_price": 110.0}
    assert set(extract.prices_state({}, NOW).values()) == {None}
