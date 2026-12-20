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


async def test_insights(hass, car) -> None:
    from custom_components.ford_triplog import statistics_views

    _entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    trips = [
        # Monday 07:00, cold, long.
        _trip("20261207T070000", "2026-12-07T07:00:00+01:00", 52.0, 2700, 80, 66, 11.0,
              avg_outside_temp_c=-2.5),
        # Monday 07:10, cold, short.
        _trip("20261214T071000", "2026-12-14T07:10:00+01:00", 1.4, 300, 66, 65, 0.77,
              start_outside_temp_c=1.0),
        # Saturday 14:00, mild, middle.
        _trip("20261219T140000", "2026-12-19T14:00:00+01:00", 8.0, 900, 65, 63, 1.3,
              avg_outside_temp_c=4.9),
        # No temperature.
        _trip("20261220T090000", "2026-12-20T09:00:00+01:00", 120.0, 5400, 90, 60, 21.0),
    ]
    for trip in trips:
        assert await storage.save_trip(dict(trip))
    db_path = storage.database.db_path
    vid = storage.database.vehicle_id
    with sqlite3.connect(db_path) as db:
        temperature = {
            row["bucket"]: row for row in statistics_views.consumption_by_temperature(db, vid, "2026-12")
        }
        distance = {row["bucket"]: row for row in statistics_views.consumption_by_distance(db, vid, None)}
        hours = statistics_views.trips_by_weekday_hour(db, vid, None)
        coverage = statistics_views.climate_coverage(db, vid, None)

    with sqlite3.connect(db_path) as db:
        long_only = statistics_views.consumption_by_temperature(db, vid, "2026-12", min_distance_km=10)
    # Only the 52 km trip is long enough.
    assert [(row["bucket"], row["trip_count"]) for row in long_only] == [(-5, 1)]
    # -2.5 °C falls into -5…0, 1.0 and 4.9 °C into 0…5.
    assert set(temperature) == {-5, 0}
    assert temperature[-5]["trip_count"] == 1
    assert temperature[0]["trip_count"] == 2
    assert temperature[0]["consumption_kwh_100km"] == round((0.77 + 1.3) * 100 / 9.4, 1)
    # Classes: <2, 2–5, 5–10, 10–25, 25–50, 50–100, >100 km.
    assert distance[0]["trip_count"] == 1
    assert distance[2]["trip_count"] == 1
    assert distance[5]["trip_count"] == 1
    assert distance[6]["trip_count"] == 1
    assert {(h["weekday"], h["hour"]): h["trip_count"] for h in hours} == {
        (0, 7): 2, (5, 14): 1, (6, 9): 1,
    }
    assert coverage == {"trip_count": 4, "with_temperature": 3}


async def test_elevation_and_preconditioning_insights(hass, car) -> None:
    from custom_components.ford_triplog import statistics_views

    _entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    trips = [
        # Up 450 m, cold, preconditioned on the grid for 20 min.
        _trip("20261205T080000", "2026-12-05T08:00:00+01:00", 40.0, 2400, 80, 68, 9.2,
              start_elevation_m=420, end_elevation_m=870, elevation_change_m=450,
              start_outside_temp_c=1.0, preconditioned=True, preconditioning_minutes=20,
              preconditioning_on_grid=True),
        # Down 450 m, cold, not preconditioned.
        _trip("20261205T170000", "2026-12-05T17:00:00+01:00", 40.0, 2400, 68, 62, 4.6,
              start_elevation_m=870, end_elevation_m=420, elevation_change_m=-450,
              start_outside_temp_c=-1.0, preconditioned=False),
        # Flat, cold, preconditioned from the battery.
        _trip("20261206T080000", "2026-12-06T08:00:00+01:00", 12.0, 900, 62, 59, 2.4,
              start_elevation_m=420, end_elevation_m=430, elevation_change_m=10,
              start_outside_temp_c=3.0, preconditioned=True, preconditioning_minutes=8,
              preconditioning_on_grid=False),
        # Too short for both, and warm.
        _trip("20261207T080000", "2026-12-07T08:00:00+01:00", 2.0, 300, 59, 58, 0.5,
              start_elevation_m=420, end_elevation_m=470, elevation_change_m=50,
              start_outside_temp_c=12.0, preconditioned=True, preconditioning_minutes=5,
              preconditioning_on_grid=True),
        # Warm, long: not in the preconditioning comparison.
        _trip("20261208T080000", "2026-12-08T08:00:00+01:00", 30.0, 1800, 58, 52, 4.0,
              start_outside_temp_c=14.0, preconditioned=False),
    ]
    for trip in trips:
        assert await storage.save_trip(dict(trip))
    with sqlite3.connect(storage.database.db_path) as db:
        vid = storage.database.vehicle_id
        elevation = {row["bucket"]: row for row in statistics_views.consumption_by_elevation(db, vid, None)}
        heating = {row["bucket"]: row for row in statistics_views.preconditioning_comparison(db, vid, "2026-12")}

    # Classes: < -300, -300…-100, -100…-30, -30…30, 30…100, 100…300, > 300 m.
    assert set(elevation) == {0, 3, 6}
    assert elevation[6]["consumption_kwh_100km"] == 23.0
    assert elevation[0]["consumption_kwh_100km"] == 11.5
    assert set(heating) == {"grid", "battery", "none"}
    assert heating["grid"]["trip_count"] == 1
    assert heating["grid"]["average_minutes"] == 20
    assert heating["battery"]["average_minutes"] == 8
    assert heating["none"]["average_minutes"] is None
    assert heating["none"]["average_temp_c"] == -1.0
