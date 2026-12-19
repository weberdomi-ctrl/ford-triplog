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
