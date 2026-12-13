"""Characterization tests: charging sessions and their link to trips.

These tests pin today's behaviour before the coordinator is split into
modules. They must pass unchanged before and after each refactoring step.
"""
from __future__ import annotations

import pytest

from .conftest import HOME, UZNACH, Car, setup_vehicle
from .test_trip_flow import SMART_TRIP_TIMEOUT, drive

BATTERY_KWH = 77.0


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-12 17:00:00+00:00")
    return Car(hass, freezer)


async def charge(car: Car, *, to_soc: int, minutes: int) -> None:
    """Plug in, let the SOC rise in steps, finish."""
    start_soc = car.state["soc"]
    await car.set(charging="IN_PROGRESS")
    steps = 4
    for i in range(1, steps + 1):
        await car.wait(minutes * 60 / steps)
        await car.set(soc=start_soc + round((to_soc - start_soc) * i / steps))
    await car.set(charging="COMPLETE")
    await car.wait(120)


async def test_home_charge_is_recorded(hass, car) -> None:
    _entry, runtime = await setup_vehicle(hass, car)

    await charge(car, to_soc=80, minutes=240)

    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1, charges
    c = charges[0]
    assert c["charge_id"] == "20261212T180000"
    assert c["start_soc"] == 50
    assert c["end_soc"] == 80
    assert c["energy_source"] == "soc_calculated"
    assert c["energy_added_kwh"] == pytest.approx(BATTERY_KWH * 0.30, abs=0.05)
    assert (c["end_latitude"], c["end_longitude"]) == HOME
    assert c["previous_trip_id"] is None
    assert c["include_in_statistics"] is True


# A charge links to the preceding trip within 30 min and 300 m
# (MAX_LINK_TIME_SECONDS / MAX_LINK_DISTANCE_METERS in coordinator.py).
TRIP_BACK_LINK_GAP = pytest.mark.xfail(
    strict=True,
    reason=(
        "Known gap: when the trip is already archived, the coordinator sets "
        "next_charge_id only on the in-memory trip and does not persist it."
    ),
)


@pytest.mark.parametrize(
    ("plug_in_after", "linked", "trip_side_stored"),
    [
        pytest.param(120, True, True, id="during_smart_trip_pause"),
        pytest.param(SMART_TRIP_TIMEOUT + 900, True, False, id="20_min_after_trip"),
        pytest.param(SMART_TRIP_TIMEOUT + 2100, False, False, id="40_min_after_trip"),
    ],
)
async def test_charge_links_to_preceding_trip(
    hass, car, plug_in_after, linked, trip_side_stored
) -> None:
    _entry, runtime = await setup_vehicle(hass, car)

    await drive(car, km=10.0, soc_used=2, to=UZNACH)
    await car.wait(plug_in_after)
    await charge(car, to_soc=80, minutes=240)
    await car.wait(SMART_TRIP_TIMEOUT)

    trips = await runtime["history"].get_all_trips()
    charges = await runtime["history"].get_all_charges()
    assert len(trips) == 1 and len(charges) == 1, (trips, charges)
    trip, chg = trips[0], charges[0]
    assert chg["start_soc"] == 48
    expected_trip_id = trip["trip_id"] if linked else None
    assert chg["previous_trip_id"] == expected_trip_id
    expected_charge_id = chg["charge_id"] if trip_side_stored else None
    assert trip["next_charge_id"] == expected_charge_id


@TRIP_BACK_LINK_GAP
async def test_archived_trip_stores_link_to_later_charge(hass, car) -> None:
    _entry, runtime = await setup_vehicle(hass, car)

    await drive(car, km=10.0, soc_used=2, to=UZNACH)
    await car.wait(SMART_TRIP_TIMEOUT + 900)
    await charge(car, to_soc=80, minutes=240)

    trips = await runtime["history"].get_all_trips()
    charges = await runtime["history"].get_all_charges()
    assert trips[0]["next_charge_id"] == charges[0]["charge_id"]
