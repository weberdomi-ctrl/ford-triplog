"""Statistics views: SQL totals match the Python statistics (parity).

The SQL views replace the Python statistics step by step; until then both
must produce the same numbers for the same archive.
"""
from __future__ import annotations

import sqlite3

import pytest

from .conftest import Car, setup_vehicle


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-19 10:00:00+00:00")
    return Car(hass, freezer)


def _trip(trip_id, start, km, seconds, start_soc, end_soc, energy, **extra):
    return {
        "trip_id": trip_id,
        "start_time": start,
        "end_time": start,
        "distance_km": km,
        "duration_seconds": seconds,
        "start_soc": start_soc,
        "end_soc": end_soc,
        "energy_used_kwh": energy,
        "consumption_kwh_100km": round(energy * 100 / km, 1) if km else None,
        "battery_capacity_kwh": 77.0,
        "start_address": {"display": "Bahnhofplatz, Rapperswil"},
        "end_address": "Zürich",
        **extra,
    }


ARCHIVE = [
    _trip("20261118T070000", "2026-11-18T07:00:00+01:00", 52.0, 2700, 80, 69, 8.47),
    _trip("20261118T170000", "2026-11-18T17:00:00+01:00", 51.0, 2900, 69, 57, 9.24),
    # Net recuperation downhill: signed negative energy is kept.
    _trip("20261201T090000", "2026-12-01T09:00:00+01:00", 6.0, 600, 50, 51, -0.77),
    # Legacy row: recuperation stored as 0, reconstructed from SOC.
    _trip("20261202T090000", "2026-12-02T09:00:00+01:00", 5.0, 500, 40, 42, 0.0),
    # Legacy row without capacity: the configured capacity is used.
    _trip("20261203T090000", "2026-12-03T09:00:00+01:00", 4.0, 400, 30, 32, 0.0,
          battery_capacity_kwh=None),
    # Zero distance: counted, but no energy.
    _trip("20261218T113000", "2026-12-18T11:30:00+01:00", 0.0, 130, 25, 25, 0.0),
    # Excluded from statistics.
    _trip("20261219T080000", "2026-12-19T08:00:00+01:00", 9.0, 800, 60, 58, 1.5,
          include_in_statistics=False),
    _trip("20261231T235000", "2026-12-31T23:50:00+01:00", 3.0, 300, 58, 57, 0.6),
    _trip("20270101T001000", "2027-01-01T00:10:00+01:00", 3.0, 300, 57, 56, 0.6),
]


async def _archive(hass, car):
    _entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    for trip in ARCHIVE:
        assert await storage.save_trip(dict(trip))
    return runtime


async def test_sql_totals_match_python_statistics(hass, car) -> None:
    runtime = await _archive(hass, car)
    python = await runtime["history"].get_statistics()
    database = runtime["coordinator"].storage.database
    sql = await database.load_trip_totals()

    assert sql["trip_count"] == python["trip_count"] == 8
    assert sql["distance_km"] == python["total_distance_km"]
    assert sql["duration_seconds"] == python["total_duration_seconds"]
    assert sql["energy_kwh"] == pytest.approx(python["total_energy_used_kwh"], abs=0.01)
    assert sql["consumption_kwh_100km"] == pytest.approx(
        python["average_trip_consumption"], abs=0.05
    )
    # Longest trip as in top_trip.
    assert sql["longest_trip_km"] == python["top_trip"]["distance_km"]


async def test_legacy_energy_is_reconstructed(hass, car) -> None:
    runtime = await _archive(hass, car)
    db_path = runtime["coordinator"].storage.database.db_path
    with sqlite3.connect(db_path) as db:
        rows = dict(db.execute(
            "SELECT trip_id, energy_kwh FROM v_trips WHERE trip_id IN "
            "('20261201T090000', '20261202T090000', '20261203T090000', '20261218T113000')"
        ).fetchall())
    capacity = runtime["coordinator"].battery_capacity
    assert rows["20261201T090000"] == pytest.approx(-0.77)
    assert rows["20261202T090000"] == pytest.approx(-2 * 77.0 / 100)
    assert rows["20261203T090000"] == pytest.approx(-2 * capacity / 100)
    assert rows["20261218T113000"] == 0.0


async def test_periods_use_the_local_calendar(hass, car) -> None:
    runtime = await _archive(hass, car)
    database = runtime["coordinator"].storage.database

    months = {row["month"]: row for row in await database.load_trip_periods("month")}
    assert set(months) == {"2026-11", "2026-12", "2027-01"}
    assert months["2026-11"]["trip_count"] == 2
    assert months["2026-11"]["distance_km"] == 103.0
    assert months["2026-11"]["driving_days"] == 1
    # 23:50 on 31 Dec local time stays in December (UTC would be 22:50).
    assert months["2026-12"]["trip_count"] == 5
    assert months["2027-01"]["trip_count"] == 1

    years = {row["year"]: row for row in await database.load_trip_periods("year")}
    assert years["2026"]["trip_count"] == 7
    assert years["2026"]["distance_km"] == 121.0

    december = await database.load_trip_totals("2026-12")
    assert december["trip_count"] == 5
    assert december["distance_km"] == 18.0
    assert (await database.load_trip_totals("2027"))["trip_count"] == 1
    only_2026 = await database.load_trip_periods("month", "2026")
    assert [row["month"] for row in only_2026] == ["2026-11", "2026-12"]


async def test_trip_view_columns(hass, car) -> None:
    runtime = await _archive(hass, car)
    db_path = runtime["coordinator"].storage.database.db_path
    with sqlite3.connect(db_path) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT * FROM v_trips WHERE trip_id = '20261118T070000'"
        ).fetchone()
        plan = " ".join(
            str(r[-1]) for r in db.execute(
                "EXPLAIN QUERY PLAN SELECT trip_id FROM trips "
                "WHERE vehicle_id = 1 AND json_extract(data, '$.start_time') >= '2026-12'"
            )
        )
    assert row["day"] == "2026-11-18"
    assert row["start_address"] == "Bahnhofplatz, Rapperswil"
    assert row["end_address"] == "Zürich"
    assert row["avg_outside_temp_c"] is None
    assert "idx_trips_start_time" in plan
