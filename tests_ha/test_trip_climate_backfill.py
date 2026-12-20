"""Backfill of outside temperature and elevation for older trips."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

from .conftest import HOME, UZNACH, Car, setup_vehicle
from .test_statistics_views import _trip
from .test_trip_climate_flow import _json_response


@pytest.fixture
def car(hass, freezer, clocked_sleep, monkeypatch):
    from custom_components.ford_triplog import trip_climate_backfill

    # The test clock is frozen; the pause between requests would never end.
    monkeypatch.setattr(trip_climate_backfill, "REQUEST_PAUSE_SECONDS", 0)
    freezer.move_to("2026-12-20 08:00:00+00:00")
    return Car(hass, freezer)


def _commute(trip_id, start, end, reverse=False, **extra):
    a, b = (UZNACH, HOME) if reverse else (HOME, UZNACH)
    return _trip(
        trip_id, start, 10.0, 1800, 80, 78, 1.6, end_time=end,
        start_latitude=a[0], start_longitude=a[1],
        end_latitude=b[0], end_longitude=b[1], **extra,
    )


def _hourly(first_day: str, days: int, base: float):
    """UTC hours with temperature = base + hour / 10."""
    start = datetime.fromisoformat(first_day)
    times, values = [], []
    for hour in range(days * 24):
        moment = start + timedelta(hours=hour)
        times.append(moment.strftime("%Y-%m-%dT%H:%M"))
        values.append(round(base + moment.hour / 10, 1))
    return {"hourly": {"time": times, "temperature_2m": values}}


async def test_backfill_fills_missing_values_only(hass, car, aioclient_mock) -> None:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from custom_components.ford_triplog import trip_climate_backfill as backfill

    archive_requests = []

    async def archive(method, url, data):
        archive_requests.append(dict(url.query))
        base = 2.0 if url.query["longitude"] == f"{HOME[1]:.2f}" else 4.0
        return _json_response(_hourly(url.query["start_date"], 40, base))

    heights = {f"{HOME[0]:.3f}": 409.0, f"{UZNACH[0]:.3f}": 420.0}

    async def elevation(method, url, data):
        return _json_response({
            "elevation": [heights[lat] for lat in url.query["latitude"].split(",")]
        })

    aioclient_mock.get(backfill.ARCHIVE_URL, side_effect=archive)
    aioclient_mock.get(backfill.ELEVATION_URL, side_effect=elevation)

    _entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    for trip in (
        # 07:00 local = 06:00 UTC at home, 07:30 local = 06:30 UTC at the office.
        _commute("20261118T070000", "2026-11-18T07:00:00+01:00", "2026-11-18T07:30:00+01:00"),
        _commute("20261202T170000", "2026-12-02T17:00:00+01:00", "2026-12-02T17:30:00+01:00",
                 reverse=True),
        # Already has a live temperature: unchanged.
        _commute("20261210T070000", "2026-12-10T07:00:00+01:00", "2026-12-10T07:30:00+01:00",
                 start_outside_temp_c=-1.0, avg_outside_temp_c=-0.5),
        # Too recent for the archive (two days old).
        _commute("20261218T070000", "2026-12-18T07:00:00+01:00", "2026-12-18T07:30:00+01:00"),
    ):
        assert await storage.save_trip(dict(trip))
    database = storage.database

    result = await backfill.async_backfill(
        hass, async_get_clientsession(hass), str(database.db_path), database.vehicle_id,
        today=date(2026, 12, 20),
    )

    assert result.trips_checked == 4
    assert result.skipped_recent == 1
    assert result.temperature_updated == 2
    assert result.elevation_updated == 4
    assert result.failed_requests == 0
    # One archive request per rounded location, over the whole date range.
    assert len(archive_requests) == 2
    assert {r["start_date"] for r in archive_requests} == {"2026-11-18"}

    with sqlite3.connect(database.db_path) as db:
        db.row_factory = sqlite3.Row
        rows = {
            row["trip_id"]: row for row in db.execute(
                "SELECT trip_id, start_outside_temp_c, end_outside_temp_c, avg_outside_temp_c, "
                "outside_temp_change_c, outside_temp_source, start_elevation_m, end_elevation_m, "
                "elevation_change_m FROM trip_climate"
            )
        }
    first = rows["20261118T070000"]
    # Home at 06:00 UTC: 2.0 + 0.6; office at 06:30 UTC: 4.0 + 0.65 interpolated.
    assert first["start_outside_temp_c"] == 2.6
    assert first["end_outside_temp_c"] == pytest.approx(4.7, abs=0.05)
    assert first["avg_outside_temp_c"] == pytest.approx(3.65, abs=0.06)
    assert first["outside_temp_source"] == "open_meteo_archive"
    assert first["start_elevation_m"] == 409
    assert first["end_elevation_m"] == 420
    assert first["elevation_change_m"] == 11
    assert rows["20261202T170000"]["elevation_change_m"] == -11
    kept = rows["20261210T070000"]
    assert kept["start_outside_temp_c"] == -1.0
    assert kept["outside_temp_source"] is None
    assert kept["start_elevation_m"] == 409
    recent = rows["20261218T070000"]
    assert recent["start_outside_temp_c"] is None
    assert recent["start_elevation_m"] == 409

    # A second run finds nothing left to do.
    again = await backfill.async_backfill(
        hass, async_get_clientsession(hass), str(database.db_path), database.vehicle_id,
        today=date(2026, 12, 20),
    )
    assert again.temperature_updated == 0
    assert again.elevation_updated == 0


def test_interpolate() -> None:
    from custom_components.ford_triplog.trip_climate_backfill import interpolate

    times = ["2026-11-18T00:00", "2026-11-18T01:00", "2026-11-18T02:00"]
    values = [1.0, 3.0, None]
    at = datetime(2026, 11, 18, 0, 30, tzinfo=timezone.utc)
    assert interpolate(times, values, at) == 2.0
    assert interpolate(times, values, at.replace(hour=1, minute=0)) == 3.0
    assert interpolate(times, values, at.replace(hour=2)) is None
    assert interpolate(times, values, at - timedelta(days=1)) is None


async def test_service_runs_in_background(hass, car, aioclient_mock) -> None:
    from custom_components.ford_triplog import trip_climate_backfill as backfill

    async def archive(method, url, data):
        return _json_response(_hourly(url.query["start_date"], 3, 1.0))

    async def elevation(method, url, data):
        return _json_response({"elevation": [400.0] * len(url.query["latitude"].split(","))})

    aioclient_mock.get(backfill.ARCHIVE_URL, side_effect=archive)
    aioclient_mock.get(backfill.ELEVATION_URL, side_effect=elevation)
    entry, runtime = await setup_vehicle(hass, car)
    assert await runtime["coordinator"].storage.save_trip(
        _commute("20261118T070000", "2026-11-18T07:00:00+01:00", "2026-11-18T07:30:00+01:00")
    )

    response = await hass.services.async_call(
        "ford_triplog", "backfill_trip_climate", {"entry_id": entry.entry_id},
        blocking=True, return_response=True,
    )
    assert response["status"] == "started"
    await hass.async_block_till_done(wait_background_tasks=True)
    database = runtime["coordinator"].storage.database
    with sqlite3.connect(database.db_path) as db:
        assert db.execute(
            "SELECT start_outside_temp_c FROM trip_climate WHERE trip_id = '20261118T070000'"
        ).fetchone()[0] == 1.6
