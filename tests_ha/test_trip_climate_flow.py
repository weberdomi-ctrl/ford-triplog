"""Trip climate context in a real Home Assistant flow (outside temperature)."""
from __future__ import annotations

import pytest

from custom_components.ford_triplog.const import CONF_OUTSIDE_TEMPERATURE

from .conftest import UZNACH, Car, setup_vehicle
from .test_trip_flow import SMART_TRIP_TIMEOUT, drive

OUTSIDE = "sensor.test_outside_temperature"


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-15 06:30:00+00:00")
    return Car(hass, freezer)


async def test_trip_stores_outside_temperature_at_start_and_end(hass, car) -> None:
    hass.states.async_set(OUTSIDE, "-2.5", {"unit_of_measurement": "°C"})
    entry, _ = await setup_vehicle(hass, car)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_OUTSIDE_TEMPERATURE: OUTSIDE}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    runtime = hass.data["ford_triplog"][entry.entry_id]

    car.state["ignition"] = "OFF"
    await drive(car, km=10.0, soc_used=2, to=UZNACH)
    hass.states.async_set(OUTSIDE, "1.5", {"unit_of_measurement": "°C"})
    await hass.async_block_till_done()
    await car.wait(SMART_TRIP_TIMEOUT + 120)

    trips = await runtime["history"].get_all_trips()
    assert len(trips) == 1, trips
    trip = trips[0]
    assert trip["start_outside_temp_c"] == pytest.approx(-2.5)
    # The end value is captured at ignition off, before the sensor changed.
    assert trip["end_outside_temp_c"] == pytest.approx(-2.5)
    assert trip["preconditioned"] in (False, None)


async def test_open_meteo_temperature_and_elevation(hass, car, aioclient_mock) -> None:
    """Open-Meteo gives temperature and terrain height at start and end."""
    from custom_components.ford_triplog.const import (
        CONF_OUTSIDE_TEMPERATURE_OPEN_METEO,
    )
    from custom_components.ford_triplog.trip_climate import (
        OPEN_METEO_ELEVATION_URL,
        OPEN_METEO_URL,
    )

    from .conftest import HOME

    temperatures = iter([3.0, 5.5])
    heights = {f"{HOME[0]:.3f}": 409.0, f"{UZNACH[0]:.3f}": 420.0}

    async def forecast(method, url, data):
        return _json_response({"current": {"temperature_2m": next(temperatures)}})

    async def elevation(method, url, data):
        return _json_response({"elevation": [heights[url.query["latitude"]]]})

    aioclient_mock.get(OPEN_METEO_URL, side_effect=forecast)
    aioclient_mock.get(OPEN_METEO_ELEVATION_URL, side_effect=elevation)

    entry, _ = await setup_vehicle(hass, car)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_OUTSIDE_TEMPERATURE_OPEN_METEO: True}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    runtime = hass.data["ford_triplog"][entry.entry_id]

    car.state["ignition"] = "OFF"
    await drive(car, km=10.0, soc_used=2, to=UZNACH)
    await car.wait(SMART_TRIP_TIMEOUT + 120)

    trips = await runtime["history"].get_all_trips()
    assert len(trips) == 1, trips
    trip = trips[0]
    assert (trip["start_outside_temp_c"], trip["end_outside_temp_c"]) == (3.0, 5.5)
    assert trip["outside_temp_change_c"] == 2.5
    assert (trip["start_elevation_m"], trip["end_elevation_m"]) == (409, 420)
    assert trip["elevation_change_m"] == 11
    # Stored in its own table, not in the trip JSON.
    import sqlite3
    db_path = runtime["coordinator"].storage.database.db_path
    with sqlite3.connect(db_path) as db:
        payload = db.execute("SELECT data FROM trips").fetchone()[0]
        row = db.execute(
            "SELECT start_outside_temp_c, end_elevation_m, preconditioned "
            "FROM trip_climate"
        ).fetchall()
    assert "start_outside_temp_c" not in payload
    assert "elevation" not in payload
    # No remote-start sensor in this test: preconditioning unknown.
    assert row == [(3.0, 420.0, None)]

    # Elevation is asked with ~100 m precision, temperature with ~1 km.
    elevation_calls = [c for c in aioclient_mock.mock_calls if "elevation" in str(c[1])]
    assert {str(c[1].query["latitude"]) for c in elevation_calls} == set(heights)


def _json_response(payload):
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMockResponse,
    )

    return AiohttpClientMockResponse("GET", "", json=payload)
