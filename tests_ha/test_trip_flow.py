"""Characterization tests: drives are recorded as trips.

These tests pin today's behaviour before the coordinator is split into
modules. They must pass unchanged before and after each refactoring step.

With Smart Trip, every ignition-off pauses the trip for ``smart_trip_timeout``
seconds (300 by default). Without it, ignition-off ends the trip.
"""
from __future__ import annotations

import pytest

from custom_components.ford_triplog.const import CONF_SMART_TRIP

from .conftest import HOME, UZNACH, Car, setup_vehicle

SMART_TRIP_TIMEOUT = 300
MIDWAY = (47.20, 8.97)


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-12 10:00:00+00:00")
    return Car(hass, freezer)


async def drive(car: Car, *, km: float, soc_used: int, to) -> None:
    """Ignition on, drive, ignition off."""
    start_km = car.state["odometer"]
    start_soc = car.state["soc"]
    await car.set(ignition="ON")
    await car.wait(60)
    await car.set(odometer=start_km + km / 2, soc=start_soc - soc_used // 2, position=MIDWAY)
    await car.wait(300)
    await car.set(odometer=start_km + km, soc=start_soc - soc_used, position=to)
    await car.wait(60)
    await car.set(ignition="OFF")


async def test_drive_is_recorded_after_smart_trip_timeout(hass, car) -> None:
    _entry, runtime = await setup_vehicle(hass, car)

    await drive(car, km=10.0, soc_used=2, to=UZNACH)
    await car.wait(60)
    assert await runtime["history"].get_all_trips() == []  # still paused

    await car.wait(SMART_TRIP_TIMEOUT + 60)
    trips = await runtime["history"].get_all_trips()
    assert len(trips) == 1, trips
    trip = trips[0]
    assert trip["trip_id"] == "20261212T110000"
    assert trip["distance_km"] == pytest.approx(10.0)
    assert (trip["start_odometer"], trip["end_odometer"]) == (1000.0, 1010.0)
    assert (trip["start_soc"], trip["end_soc"]) == (50, 48)
    assert trip["energy_used_kwh"] == pytest.approx(1.54)
    assert trip["consumption_kwh_100km"] == pytest.approx(15.4)
    assert trip["duration_seconds"] == pytest.approx(420, abs=5)
    assert (trip["start_latitude"], trip["start_longitude"]) == HOME
    assert (trip["end_latitude"], trip["end_longitude"]) == UZNACH
    assert trip["next_charge_id"] is None


async def test_resume_within_smart_trip_is_one_trip(hass, car) -> None:
    _entry, runtime = await setup_vehicle(hass, car)

    await drive(car, km=6.0, soc_used=2, to=MIDWAY)
    await car.wait(120)  # short stop, below the Smart Trip timeout
    await drive(car, km=4.0, soc_used=2, to=UZNACH)
    await car.wait(SMART_TRIP_TIMEOUT + 120)

    trips = await runtime["history"].get_all_trips()
    assert len(trips) == 1, trips
    assert trips[0]["distance_km"] == pytest.approx(10.0)
    assert trips[0]["start_soc"] == 50
    assert trips[0]["end_soc"] == 46


@pytest.mark.parametrize("stop", [20, 120])
async def test_short_stop_without_smart_trip_is_two_trips(hass, car, stop) -> None:
    """The switch was stored but ignored: short stops were always merged."""
    _entry, runtime = await setup_vehicle(hass, car, **{CONF_SMART_TRIP: False})

    await drive(car, km=6.0, soc_used=2, to=MIDWAY)
    await car.wait(stop)
    await drive(car, km=4.0, soc_used=2, to=UZNACH)
    await car.wait(120)  # no Smart Trip timeout, only the wait for a fresh GPS

    trips = sorted(
        await runtime["history"].get_all_trips(), key=lambda trip: trip["start_time"]
    )
    assert [trip["distance_km"] for trip in trips] == pytest.approx([6.0, 4.0])
    assert [(trip["start_soc"], trip["end_soc"]) for trip in trips] == [(50, 48), (48, 46)]
    assert (trips[0]["end_latitude"], trips[0]["end_longitude"]) == MIDWAY
    assert (trips[1]["end_latitude"], trips[1]["end_longitude"]) == UZNACH
