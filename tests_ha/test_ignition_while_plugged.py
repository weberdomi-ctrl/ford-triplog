"""Ignition ON while plugged in (heating at a charger) is no trip.

Live case 16.12.2026: DC charge in Wädenswil, ignition ON for the heating
during the charge. Triplog started a trip at 18:51 with the SOC of the
charge start; the trip only really began at unplugging (19:05).
"""
from __future__ import annotations

import pytest

from .conftest import HOME, UZNACH, Car, setup_vehicle
from .test_trip_flow import SMART_TRIP_TIMEOUT, drive

PLUG = "sensor.test_car_plug"


@pytest.fixture(autouse=True)
def fordpass_plug_sensor(monkeypatch):
    import custom_components.ford_triplog as component

    monkeypatch.setattr(
        component, "async_detect_vehicle_plug_entity",
        lambda hass, config, identity=None: PLUG,
    )


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-16 17:05:00+00:00")
    return Car(hass, freezer)


async def plug(hass, connected: bool) -> None:
    hass.states.async_set(PLUG, "CONNECTED" if connected else "DISCONNECTED")
    await hass.async_block_till_done()


async def test_heating_while_charging_starts_trip_at_unplug(hass, car) -> None:
    hass.states.async_set(PLUG, "DISCONNECTED")
    car.state["soc"] = 66
    _entry, runtime = await setup_vehicle(hass, car)
    coordinator = runtime["coordinator"]

    # Drive to the charger, park, plug in, charge.
    await drive(car, km=30.0, soc_used=11, to=UZNACH)
    await plug(hass, True)
    await car.set(charging="IN_PROGRESS")
    await car.wait(SMART_TRIP_TIMEOUT + 120)
    assert len(await runtime["history"].get_all_trips()) == 1

    # Ignition ON for the heating while charging: no trip.
    await car.set(ignition="ON")
    await car.wait(60)
    for soc in (65, 72, 80):
        await car.set(soc=soc)
        await car.wait(300)
    assert coordinator.current_trip is None
    await car.set(charging="COMPLETED")
    await car.wait(30)
    assert coordinator.current_trip is None  # cable still connected

    # Unplug and drive home: the trip starts now, at 80 %.
    await plug(hass, False)
    await car.wait(30)
    assert coordinator.current_trip is not None
    start_km = car.state["odometer"]
    await car.set(odometer=start_km + 22, soc=75, position=HOME)
    await car.wait(60)
    await car.set(ignition="OFF")
    await car.wait(SMART_TRIP_TIMEOUT + 120)

    trips = sorted(
        await runtime["history"].get_all_trips(), key=lambda t: t["start_time"]
    )
    assert len(trips) == 2, trips
    home = trips[1]
    assert home["start_soc"] == 80
    assert home["end_soc"] == 75
    assert home["distance_km"] == pytest.approx(22, abs=1)


async def test_ignition_off_while_plugged_is_no_trip(hass, car) -> None:
    hass.states.async_set(PLUG, "CONNECTED")
    _entry, runtime = await setup_vehicle(hass, car)
    await car.set(charging="IN_PROGRESS")
    await car.set(ignition="ON")
    await car.wait(600)
    await car.set(ignition="OFF")
    await car.wait(SMART_TRIP_TIMEOUT + 120)
    assert await runtime["history"].get_all_trips() == []
    assert runtime["coordinator"]._trip_start_waiting_for_unplug is False


async def test_moving_odometer_starts_trip_despite_stuck_plug(hass, car) -> None:
    """Safeguard: a plug sensor stuck on CONNECTED must not lose a drive."""
    hass.states.async_set(PLUG, "CONNECTED")
    _entry, runtime = await setup_vehicle(hass, car)
    await car.set(ignition="ON")
    await car.wait(60)
    assert runtime["coordinator"].current_trip is None
    await car.set(odometer=car.state["odometer"] + 1)
    await car.wait(30)
    assert runtime["coordinator"].current_trip is not None
