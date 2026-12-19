"""Panel statistics tab: driving statistics per month, year and overall."""
from __future__ import annotations

import sqlite3

import pytest
from homeassistant.setup import async_setup_component

from .conftest import HOME, UZNACH, Car, setup_vehicle
from .test_panel_zones import _Connection
from .test_statistics_views import _trip


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-19 10:00:00+00:00")
    return Car(hass, freezer)


def _commute(trip_id, start, km, energy, reverse=False):
    a, b = (UZNACH, HOME) if reverse else (HOME, UZNACH)
    return _trip(
        trip_id, start, km, 1800, 80, 70, energy,
        start_latitude=a[0], start_longitude=a[1],
        end_latitude=b[0], end_longitude=b[1],
        start_address={"display": "Bahnhofplatz, 8640 Rapperswil", "city": "Rapperswil"},
        end_address={"display": "Wiesentalstrasse 4, 8730 Uznach", "city": "Uznach"},
    )


async def _statistics(hass, **query):
    from custom_components.ford_triplog.panel import async_statistics

    connection = _Connection()
    async_statistics(hass, connection, {"id": 1, "type": "ford_triplog/statistics", **query})
    await hass.async_block_till_done(wait_background_tasks=True)
    return connection


async def test_month_year_and_all(hass, car) -> None:
    await hass.config.async_update(latitude=HOME[0], longitude=HOME[1], location_name="Home")
    assert await async_setup_component(
        hass, "zone",
        {"zone": [{"name": "Work", "latitude": UZNACH[0], "longitude": UZNACH[1], "radius": 150}]},
    )
    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    for trip in (
        _commute("20261118T070000", "2026-11-18T07:00:00+01:00", 10.0, 1.6),
        _commute("20261201T070000", "2026-12-01T07:00:00+01:00", 10.0, 1.8),
        _commute("20261201T170000", "2026-12-01T17:00:00+01:00", 10.0, 1.9, reverse=True),
        _commute("20261202T070000", "2026-12-02T07:00:00+01:00", 10.0, 2.0),
        _trip("20261205T100000", "2026-12-05T10:00:00+01:00", 120.0, 5400, 90, 60, 21.0),
    ):
        assert await storage.save_trip(dict(trip))

    month = await _statistics(hass, entry_id=entry.entry_id, period="month", key="2026-12")
    assert month.error is None, month.error
    data = month.result
    assert data["key"] == "2026-12"
    assert data["totals"]["trip_count"] == 4
    assert data["totals"]["distance_km"] == 150.0
    assert data["previous_key"] == "2026-11"
    assert data["previous_totals"]["distance_km"] == 10.0
    assert [row["key"] for row in data["breakdown"]] == ["2026-12-01", "2026-12-02", "2026-12-05"]
    assert data["top_trips"][0]["distance_km"] == 120.0
    routes = {(r["from"], r["to"]): r for r in data["top_routes"]}
    # Zone names win over the stored town.
    assert routes[("Home", "Work")]["count"] == 2
    assert routes[("Home", "Work")]["consumption_kwh_100km"] == 19.0
    assert routes[("Work", "Home")]["count"] == 1
    assert data["top_routes"][0]["from"] == "Home"
    assert data["top_destinations"][0] == {"name": "Work", "count": 2}
    # Without a zone, the town (or the last part of the address) is used.
    assert ("Rapperswil", "Zürich") in routes
    assert data["first_day"] == "2026-11-18"

    year = await _statistics(hass, entry_id=entry.entry_id, period="year", key="2026")
    assert [row["key"] for row in year.result["breakdown"]] == ["2026-11", "2026-12"]
    assert year.result["previous_key"] == "2025"
    assert year.result["previous_totals"]["trip_count"] == 0

    overall = await _statistics(hass, entry_id=entry.entry_id, period="all")
    assert overall.result["key"] is None
    assert overall.result["previous_totals"] is None
    assert overall.result["totals"]["trip_count"] == 5

    # Default: the current month (frozen clock: December 2026).
    default = await _statistics(hass, entry_id=entry.entry_id)
    assert default.result["key"] == "2026-12"


async def test_invalid_period_and_vehicle(hass, car) -> None:
    entry, _runtime = await setup_vehicle(hass, car)
    bad_key = await _statistics(hass, entry_id=entry.entry_id, period="month", key="2026-13")
    assert bad_key.error[0] == "invalid_format"
    unknown = await _statistics(hass, entry_id="nope")
    assert unknown.error[0] == "not_found"


def _charge(charge_id, start, kwh, cost, source, billed=None):
    return {
        "charge_id": charge_id, "start_time": start, "end_time": start,
        "start_soc": 40, "end_soc": 80, "energy_added_kwh": kwh,
        "energy_billed_kwh": billed, "cost_total": cost, "currency": "CHF",
        "cost_source": source,
    }


async def test_costs_and_running_month_comparison(hass, car) -> None:
    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    for trip in (
        _commute("20261118T070000", "2026-11-18T07:00:00+01:00", 10.0, 1.6),
        # After 19 November: not part of the comparison with 1-19 December.
        _commute("20261125T070000", "2026-11-25T07:00:00+01:00", 40.0, 6.0),
        _commute("20261201T070000", "2026-12-01T07:00:00+01:00", 20.0, 4.0),
    ):
        assert await storage.save_trip(dict(trip))
    for charge in (
        _charge("20261202T180000", "2026-12-02T18:00:00+01:00", 30.0, 12.0, "home_tariff", billed=32.0),
        _charge("20261210T070000", "2026-12-10T07:00:00+01:00", 20.0, 9.0, "ocr"),
        _charge("20261212T070000", "2026-12-12T07:00:00+01:00", 5.0, None, "none"),
    ):
        assert await storage.save_charge(dict(charge))
    db_path = storage.database.db_path
    with sqlite3.connect(db_path) as db:
        db.execute(
            "INSERT INTO vehicle_expenses (vehicle_id, expense_group, category, amount, "
            "currency, expense_date, created_at, updated_at) VALUES "
            "(?, 'other', 'parking', 15.0, 'CHF', '2026-12-05', 'x', 'x')",
            (storage.database.vehicle_id,),
        )

    result = await _statistics(hass, entry_id=entry.entry_id, period="month", key="2026-12")
    data = result.result
    assert data["previous_until"] == "2026-11-20"
    assert data["previous_totals"]["distance_km"] == 10.0
    places = {row["place"]: row for row in data["charge_costs"]}
    assert places["home"]["cost"] == 12.0
    assert places["home"]["price_per_kwh"] == pytest.approx(12.0 / 32.0, abs=1e-4)
    assert places["external"]["charge_count"] == 2
    assert places["external"]["cost"] == 9.0
    assert places["external"]["price_per_kwh"] == pytest.approx(0.45)
    assert data["vehicle_costs"]["other_costs"] == 15.0
    # Costs before the first recorded trip (18 Nov) are left out.
    with sqlite3.connect(db_path) as db:
        db.execute(
            "INSERT INTO vehicle_expenses (vehicle_id, expense_group, category, amount, "
            "currency, expense_date, created_at, updated_at) VALUES "
            "(?, 'other', 'parking', 99.0, 'CHF', '2026-10-05', 'x', 'x')",
            (storage.database.vehicle_id,),
        )
    year = await _statistics(hass, entry_id=entry.entry_id, period="year", key="2026")
    assert year.result["vehicle_costs"]["other_costs"] == 15.0
    assert data["currency"]

    # A finished month is compared in full.
    november = await _statistics(hass, entry_id=entry.entry_id, period="month", key="2026-11")
    assert november.result["previous_until"] is None


async def test_vehicle_overview(hass, car) -> None:
    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    vid = storage.database.vehicle_id
    trip = _commute("20261201T070000", "2026-12-01T07:00:00+01:00", 20.0, 4.0)
    trip["end_odometer"] = 41200
    assert await storage.save_trip(trip)
    with sqlite3.connect(storage.database.db_path) as db:
        db.execute(
            "INSERT OR REPLACE INTO vehicle_details (vehicle_id, vin, registration_number, make, model, "
            "first_registration, power_kw, created_at, updated_at) VALUES "
            "(?, 'TESTVIN0000000001', 'SG 12345', 'Ford', 'Explorer', '15.10.2024', 210, 'x', 'x')",
            (vid,),
        )
        db.execute(
            "INSERT INTO vehicle_financing (vehicle_id, financing_type, provider, start_date, "
            "duration_months, first_payment, regular_payment, number_of_payments, annual_mileage, "
            "currency, created_at, updated_at) VALUES "
            "(?, 'leasing', 'Bank', '2024-10-15', 48, 0, 835.56, 48, 15000, 'CHF', 'x', 'x')",
            (vid,),
        )
        db.execute(
            "UPDATE vehicle_financing SET excess_km_rate = 0.1 WHERE vehicle_id = ?",
            (vid,),
        )
        db.execute(
            "INSERT INTO vehicle_warranties (vehicle_id, warranty_type, duration_years, "
            "mileage_limit_km, created_at, updated_at) VALUES "
            "(?, 'hv_battery', 8, 160000, 'x', 'x'), (?, 'vehicle', 2, NULL, 'x', 'x')",
            (vid, vid),
        )

    result = await _statistics(hass, entry_id=entry.entry_id, period="month", key="2026-12")
    info = result.result["vehicle"]
    assert info["vin"] == "TESTVIN0000000001"
    assert info["first_registration"] == "2024-10-15"
    assert info["odometer_km"] == 41200
    financing = info["financing"]
    assert financing["end_date"] == "2028-10-14"
    assert financing["allowed_km"] == 60000
    # 795 days since 15 Oct 2024 at 15,000 km a year.
    assert financing["allowed_km_today"] == round(15000 * 795 / 365.25)
    assert financing["driven_km"] == 41200
    # 41,200 km in 795 of 1,460 days -> about 75,660 km at the end.
    assert financing["projected_km"] == round(41200 * 1460 / 795)
    assert financing["projected_excess_km"] == financing["projected_km"] - 60000
    assert financing["projected_excess_cost"] == round(financing["projected_excess_km"] * 0.1, 2)
    warranties = {w["type"]: w for w in info["warranties"]}
    assert [w["type"] for w in info["warranties"]] == ["vehicle", "hv_battery"]
    assert warranties["vehicle"]["end_date"] == "2026-10-15"
    assert warranties["vehicle"]["days_left"] < 0
    assert warranties["hv_battery"]["end_date"] == "2032-10-15"
    assert warranties["hv_battery"]["km_left"] == 118800
    assert info["insurance"] is None
