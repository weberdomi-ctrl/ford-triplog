"""Ignition cycles without driving are no trips (live 17.12.2026)."""
from __future__ import annotations

import pytest

from .conftest import Car, setup_vehicle
from .test_trip_flow import SMART_TRIP_TIMEOUT, drive
from .conftest import UZNACH


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-17 05:35:00+00:00")
    return Car(hass, freezer)


async def ignition_cycle(car: Car, seconds: int) -> None:
    await car.set(ignition="ON")
    await car.wait(seconds)
    await car.set(ignition="OFF")
    await car.wait(SMART_TRIP_TIMEOUT + 120)


async def test_short_ignition_without_driving_is_discarded(hass, car) -> None:
    _entry, runtime = await setup_vehicle(hass, car)
    await ignition_cycle(car, 70)  # fetch something from the car
    assert await runtime["history"].get_all_trips() == []
    # Nothing is left to recover at the next restart (live 26.12.2026).
    assert await runtime["coordinator"].storage.load_current_trip() is None

    # The real drive afterwards is stored as usual.
    car.state["ignition"] = "OFF"
    await drive(car, km=53.0, soc_used=14, to=UZNACH)
    await car.wait(SMART_TRIP_TIMEOUT + 120)
    trips = await runtime["history"].get_all_trips()
    assert [round(t["distance_km"]) for t in trips] == [53]


async def test_long_standstill_with_ignition_is_kept(hass, car) -> None:
    """Ten minutes with ignition ON is kept (rule is only for short cycles)."""
    _entry, runtime = await setup_vehicle(hass, car)
    await ignition_cycle(car, 600)
    trips = await runtime["history"].get_all_trips()
    assert len(trips) == 1 and trips[0]["distance_km"] == 0
