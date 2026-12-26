"""A phone serves as vehicle position and stays at home (live 26.12.2026).

The JAC has no GPS of its own; one of the two phones is configured as vehicle
tracker. The other person drove 53 km: Triplog found the right phone trace by
the odometer, then discarded it because the "vehicle" was still at home.
"""
from __future__ import annotations

import pytest

from custom_components.ford_triplog.const import (
    CONF_ROUTE_DEVICE_TRACKER_ENTITY,
    CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY,
    CONF_ROUTE_SOURCE_TYPE,
    CONF_ROUTE_TRACKER_ENABLED,
    CONF_TRACKER,
    ROUTE_SOURCE_HA_DEVICE_TRACKER,
)

from .conftest import HOME, UZNACH, VEHICLE, Car, setup_vehicle

DRIVER = "device_tracker.driver_phone"
OWNER = "device_tracker.owner_phone"
SHOP = (47.2253, 9.0486)  # 5 km east of UZNACH


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-26 05:20:00+00:00")
    return Car(hass, freezer)


def _phone(hass, position, accuracy=6) -> None:
    hass.states.async_set(DRIVER, "not_home", {
        "source_type": "gps", "latitude": position[0], "longitude": position[1],
        "gps_accuracy": accuracy, "speed": 10,
    })


async def _setup(hass, car, *, vehicle_is_phone: bool):
    _phone(hass, HOME)
    entry, _runtime = await setup_vehicle(hass, car)
    primary = VEHICLE[CONF_TRACKER] if vehicle_is_phone else OWNER
    hass.config_entries.async_update_entry(entry, options={
        **entry.options,
        CONF_ROUTE_TRACKER_ENABLED: True,
        CONF_ROUTE_SOURCE_TYPE: ROUTE_SOURCE_HA_DEVICE_TRACKER,
        CONF_ROUTE_DEVICE_TRACKER_ENTITY: primary,
        CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY: DRIVER,
    })
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    return hass.data["ford_triplog"][entry.entry_id]


async def _drive(hass, car, start, end, km, *, quiet_before_stop=0) -> None:
    """The driver's phone moves; the vehicle position jitters at home."""
    odometer = car.state["odometer"]
    await car.set(ignition="ON")
    await car.wait(5)
    _phone(hass, (start[0] + 1e-5, start[1]))
    await hass.async_block_till_done()
    steps = 20
    for step in range(1, steps + 1):
        await car.wait(30)
        _phone(hass, tuple(a + (b - a) * step / steps for a, b in zip(start, end)))
        await car.set(odometer=odometer + round(km * step / steps),
                      position=(HOME[0] + step * 1e-6, HOME[1]))
    await car.wait(quiet_before_stop)
    await car.set(ignition="OFF", position=(HOME[0], HOME[1] + 1e-5))
    await car.wait(120)
    await car.set(position=(HOME[0], HOME[1] + 3e-5))
    await car.wait(500)


def _near(position, expected) -> bool:
    return position == pytest.approx(expected, abs=0.002)


@pytest.mark.parametrize("quiet_before_stop", [0, 90])
async def test_trip_ends_where_the_driving_phone_is(hass, car, quiet_before_stop) -> None:
    runtime = await _setup(hass, car, vehicle_is_phone=True)

    await _drive(hass, car, HOME, UZNACH, 13, quiet_before_stop=quiet_before_stop)
    await _drive(hass, car, UZNACH, SHOP, 5, quiet_before_stop=quiet_before_stop)

    trips = sorted(await runtime["history"].get_all_trips(), key=lambda t: t["start_time"])
    assert [t["distance_km"] for t in trips] == [13, 5]
    first, second = trips
    assert _near((first["start_latitude"], first["start_longitude"]), HOME)
    assert _near((first["end_latitude"], first["end_longitude"]), UZNACH)
    assert _near((second["start_latitude"], second["start_longitude"]), UZNACH)
    assert _near((second["end_latitude"], second["end_longitude"]), SHOP)

    database = runtime["coordinator"].storage.database
    for trip in trips:
        route = await database.load_route(trip["trip_id"])
        assert route["source_type"] == ROUTE_SOURCE_HA_DEVICE_TRACKER
        assert len(route["points"]) >= 20


async def test_real_vehicle_gps_stays_authoritative(hass, car) -> None:
    """Unchanged: a vehicle with its own GPS overrules a phone elsewhere."""
    runtime = await _setup(hass, car, vehicle_is_phone=False)
    await _drive(hass, car, HOME, UZNACH, 13)
    (trip,) = await runtime["history"].get_all_trips()
    assert _near((trip["end_latitude"], trip["end_longitude"]), HOME)


@pytest.mark.parametrize("before_ignition_off", [True, False])
async def test_charge_after_the_trip_is_where_the_vehicle_is(
    hass, car, before_ignition_off
) -> None:
    """Live: charging started 10 s before ignition OFF, with the position at home."""
    runtime = await _setup(hass, car, vehicle_is_phone=True)
    if before_ignition_off:
        original = car.set

        async def _set(**changes):
            if changes.get("ignition") == "OFF":
                await original(charging="IN_PROGRESS")
                await car.wait(10)
            await original(**changes)

        car.set = _set
        await _drive(hass, car, HOME, UZNACH, 13)
        car.set = original
    else:
        await _drive(hass, car, HOME, UZNACH, 13)
        await car.set(charging="IN_PROGRESS")
    for soc in (60, 70, 80):
        await car.wait(600)
        await car.set(soc=soc)
    await car.set(charging="COMPLETED")
    await car.wait(700)

    (charge,) = await runtime["history"].get_all_charges()
    for name in ("start", "end"):
        assert _near((charge[f"{name}_latitude"], charge[f"{name}_longitude"]), UZNACH), name


async def test_relocating_a_charge_drops_the_home_tariff(hass, car) -> None:
    """Repair: a charge moved away from home no longer has the home price."""
    from .test_panel_repair import _charge, _repair, _stored

    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    charge = _charge("20261226T084226", "2026-12-26T08:42:26+01:00", "2026-12-26T09:30:00+01:00",
                     20.0, 7.57, "home_tariff")
    charge["energy_cost"] = 7.57
    charge["cost_finalized"] = True
    assert await storage.save_charge(dict(charge))
    moved = await _repair(hass, entry, action="update_charge", charge_id=charge["charge_id"],
                          changes={"start_latitude": UZNACH[0], "start_longitude": UZNACH[1]})
    assert moved.error is None, moved.error
    data = _stored(storage.database.db_path, "charges", "charge_id", charge["charge_id"])
    assert (data["cost_total"], data["cost_source"]) == (None, "none")
