"""Panel: trips are labelled with Home Assistant zone names when available."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from homeassistant.setup import async_setup_component

from .conftest import HOME, UZNACH, Car, setup_vehicle
from .test_trip_flow import SMART_TRIP_TIMEOUT, drive


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-12 10:00:00+00:00")
    return Car(hass, freezer)


class _Connection:
    """Captures the result of a websocket handler (no real websocket)."""

    def __init__(self) -> None:
        self.result = None
        self.error = None
        self.user = SimpleNamespace(id="test", is_admin=True)

    def async_handle_exception(self, msg, err) -> None:
        raise err

    def send_result(self, msg_id, result=None) -> None:
        self.result = result

    def send_error(self, msg_id, code, message) -> None:
        self.error = (code, message)


async def _logbook(hass, entry_id):
    from custom_components.ford_triplog.panel import async_logbook

    connection = _Connection()
    async_logbook(
        hass, connection,
        {"id": 1, "type": "ford_triplog/logbook", "entry_id": entry_id, "date": "2026-12-12"},
    )
    # async_response runs the handler as a background task.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert connection.error is None, connection.error
    return [row for row in connection.result["rows"] if row["type"] == "trip"]


async def test_trip_endpoints_use_zone_names(hass, car) -> None:
    await hass.config.async_update(latitude=HOME[0], longitude=HOME[1], location_name="Home")
    assert await async_setup_component(
        hass,
        "zone",
        {"zone": [{"name": "Gilomen", "latitude": UZNACH[0], "longitude": UZNACH[1], "radius": 150}]},
    )
    entry, _runtime = await setup_vehicle(hass, car)

    await drive(car, km=10.0, soc_used=2, to=UZNACH)
    await car.wait(SMART_TRIP_TIMEOUT + 120)

    trips = await _logbook(hass, entry.entry_id)
    assert len(trips) == 1, trips
    assert trips[0]["start_zone"] == "Home"
    assert trips[0]["end_zone"] == "Gilomen"
    # The address stays available for the details.
    assert "Uznach" in (trips[0]["end_location"] or "")


async def test_trip_without_zone_keeps_place_name(hass, car) -> None:
    assert await async_setup_component(hass, "zone", {})
    entry, _runtime = await setup_vehicle(hass, car)

    await drive(car, km=10.0, soc_used=2, to=UZNACH)
    await car.wait(SMART_TRIP_TIMEOUT + 120)

    trips = await _logbook(hass, entry.entry_id)
    assert trips[0]["end_zone"] is None
    assert "Uznach" in (trips[0]["end_location"] or "")
