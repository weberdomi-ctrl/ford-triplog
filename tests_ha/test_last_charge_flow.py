"""FordPass Last Charge that arrives only after the local charge was saved.

Live case 13.12.2026: the charge was finalized locally after the 300 s wait,
FordPass updated its Last Charge sensor only later (seen at an HA restart),
and the startup reconcile stored the same charge a second time.
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.util import dt as dt_util

from custom_components.ford_triplog.const import CONF_LAST_CHARGE

from .conftest import HOME, Car, setup_vehicle

LAST_CHARGE = "sensor.test_car_last_charge"
PLUG = "sensor.test_car_plug"


def ford_last_charge(begin, end, plug_out, first_soc, last_soc, kwh):
    iso = lambda value: value.astimezone(dt_util.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    return {
        "chargerType": "AC_BASIC",
        "energyConsumed": kwh,
        "energyTransferDuration": {
            "begin": iso(begin), "end": iso(end),
            "totalTime": int((end - begin).total_seconds()),
        },
        "eventType": "ChargeData",
        "location": {
            "address": {"address1": "1 Bahnhofplatz", "address2": None,
                        "city": "Rapperswil-Jona", "country": "CHE",
                        "postalCode": "8640", "state": "SG"},
            "latitude": HOME[0], "longitude": HOME[1],
        },
        "plugDetails": {
            "plugInTime": iso(begin), "plugOutTime": iso(plug_out),
            "totalPluggedInTime": int((plug_out - begin).total_seconds()),
        },
        "stateOfCharge": {"firstSOC": first_soc, "lastSOC": last_soc,
                          "socDifference": last_soc - first_soc},
        "timeStamp": iso(plug_out + timedelta(minutes=1)),
        "unit_of_measurement": "kWh",
    }


@pytest.fixture(autouse=True)
def fordpass_plug_sensor(monkeypatch):
    """Behave like a FordPass vehicle that exposes an EV plug sensor."""
    import custom_components.ford_triplog as component

    monkeypatch.setattr(
        component, "async_detect_vehicle_plug_entity", lambda hass, config, identity=None: PLUG
    )


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-13 13:40:00+00:00")
    return Car(hass, freezer)


@pytest.mark.parametrize(
    "fordpass_ready_at_start",
    [pytest.param(True, id="fordpass_ready"), pytest.param(False, id="fordpass_unavailable_first")],
)
async def test_late_last_charge_after_restart_is_not_a_second_charge(
    hass, car, fordpass_ready_at_start
) -> None:
    old = ford_last_charge(
        dt_util.parse_datetime("2026-12-12T11:46:00Z"),
        dt_util.parse_datetime("2026-12-12T15:58:00Z"),
        dt_util.parse_datetime("2026-12-12T16:10:00Z"), 22, 80, 42.0,
    )
    hass.states.async_set(LAST_CHARGE, "42.0", old)
    hass.states.async_set(PLUG, "DISCONNECTED")
    car.state["soc"] = 74
    entry, runtime = await setup_vehicle(hass, car)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_LAST_CHARGE: LAST_CHARGE}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    runtime = hass.data["ford_triplog"][entry.entry_id]

    # Plug in and charge 74 -> 80 %.
    hass.states.async_set(PLUG, "CONNECTED")
    await hass.async_block_till_done()
    begin = dt_util.utcnow()
    await car.set(charging="IN_PROGRESS")
    for soc in (76, 78, 80):
        await car.wait(600)
        await car.set(soc=soc)
    end = dt_util.utcnow()
    await car.set(charging="COMPLETED")
    # Live case: unplugged 19 minutes after charging completed.
    await car.wait(19 * 60)
    # Unplug; FordPass does not update Last Charge within the 300 s wait.
    hass.states.async_set(PLUG, "DISCONNECTED")
    await hass.async_block_till_done()
    plug_out = dt_util.utcnow()
    await car.wait(400)

    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1, charges
    local_id = charges[0]["charge_id"]
    print("LOCAL", charges[0]["start_time"], charges[0]["end_time"], charges[0].get("completion_time"))

    # FordPass publishes the dataset later; Triplog sees it at the next start.
    late = ford_last_charge(begin - timedelta(seconds=2), end + timedelta(seconds=4),
                            plug_out - timedelta(seconds=5), 74, 80, 4.0)
    if fordpass_ready_at_start:
        hass.states.async_set(LAST_CHARGE, "4.0", late)
    else:
        # Live order at an HA restart: FordPass entities start unavailable.
        hass.states.async_set(LAST_CHARGE, "unavailable", {})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    if not fordpass_ready_at_start:
        await car.wait(2)
        hass.states.async_set(LAST_CHARGE, "4.0", late)
        await hass.async_block_till_done()
    await car.wait(60)
    runtime = hass.data["ford_triplog"][entry.entry_id]

    charges = await runtime["history"].get_all_charges()
    print("CHARGES", [(c["charge_id"], c["start_time"], c["end_time"], c.get("energy_source")) for c in charges])
    assert [c["charge_id"] for c in charges] == [local_id]


async def test_last_charge_during_wait_matches_after_long_plug_time(hass, car) -> None:
    """FordPass publishes within the 300 s wait, plug-out 19 min after completion."""
    old = ford_last_charge(
        dt_util.parse_datetime("2026-12-12T11:46:00Z"),
        dt_util.parse_datetime("2026-12-12T15:58:00Z"),
        dt_util.parse_datetime("2026-12-12T16:10:00Z"), 22, 80, 42.0,
    )
    hass.states.async_set(LAST_CHARGE, "42.0", old)
    hass.states.async_set(PLUG, "DISCONNECTED")
    car.state["soc"] = 74
    entry, _runtime = await setup_vehicle(hass, car)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_LAST_CHARGE: LAST_CHARGE}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    runtime = hass.data["ford_triplog"][entry.entry_id]

    hass.states.async_set(PLUG, "CONNECTED")
    await hass.async_block_till_done()
    begin = dt_util.utcnow()
    await car.set(charging="IN_PROGRESS")
    for soc in (76, 78, 80):
        await car.wait(600)
        await car.set(soc=soc)
    end = dt_util.utcnow()
    await car.set(charging="COMPLETED")
    await car.wait(19 * 60)
    hass.states.async_set(PLUG, "DISCONNECTED")
    await hass.async_block_till_done()
    plug_out = dt_util.utcnow()
    await car.wait(60)
    hass.states.async_set(
        LAST_CHARGE, "4.0",
        ford_last_charge(begin - timedelta(seconds=2), end + timedelta(seconds=4),
                         plug_out - timedelta(seconds=5), 74, 80, 4.0),
    )
    await hass.async_block_till_done()
    await car.wait(400)

    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1, charges
    assert charges[0]["energy_source"] == "ford_last_charge"
    assert charges[0]["energy_added_kwh"] == pytest.approx(4.0)


@pytest.mark.parametrize("ford_in_time", [True, False])
async def test_end_soc_is_the_level_when_charging_ended(hass, car, ford_in_time) -> None:
    """Live 21./22.12.2026: charged to 100 %, 96 % after preheating, unplugged."""
    from .test_panel_repair import _repair

    old = ford_last_charge(
        dt_util.parse_datetime("2026-12-12T11:46:00Z"),
        dt_util.parse_datetime("2026-12-12T15:58:00Z"),
        dt_util.parse_datetime("2026-12-12T16:10:00Z"), 22, 80, 42.0,
    )
    hass.states.async_set(LAST_CHARGE, "42.0", old)
    hass.states.async_set(PLUG, "DISCONNECTED")
    car.state["soc"] = 70
    entry, _runtime = await setup_vehicle(hass, car)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_LAST_CHARGE: LAST_CHARGE}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_set(PLUG, "CONNECTED")
    await hass.async_block_till_done()
    begin = dt_util.utcnow()
    await car.set(charging="IN_PROGRESS")
    for soc in (80, 90, 99):
        await car.wait(1200)
        await car.set(soc=soc)
    await car.set(charging="COMPLETED")
    await car.set(soc=100)  # reported a little after the end
    await car.wait(7 * 3600)
    for soc in (98, 96, 94):  # preheating
        await car.set(soc=soc)
        await car.wait(300)
    hass.states.async_set(PLUG, "DISCONNECTED")
    await hass.async_block_till_done()
    plug_out = dt_util.utcnow()
    ford = ford_last_charge(begin, plug_out, plug_out, 70, 94, 24.0)
    if ford_in_time:
        await car.wait(30)
        hass.states.async_set(LAST_CHARGE, "24.0", ford)
        await hass.async_block_till_done()
    await car.wait(400)
    if not ford_in_time:
        hass.states.async_set(LAST_CHARGE, "24.0", ford)
        await hass.async_block_till_done()
        await car.wait(60)

    runtime = hass.data["ford_triplog"][entry.entry_id]
    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1, charges
    charge = charges[0]
    assert (charge["start_soc"], charge["end_soc"], charge["fordpass_end_soc"]) == (70, 100, 94)
    assert charge["energy_added_kwh_fordpass"] == 24.0

    # The next start keeps it, and a value corrected by the user as well.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await car.wait(60)
    runtime = hass.data["ford_triplog"][entry.entry_id]
    charges = await runtime["history"].get_all_charges()
    assert [c["end_soc"] for c in charges] == [100]
    saved = await _repair(hass, entry, action="update_charge",
                          charge_id=charge["charge_id"], changes={"end_soc": 97})
    assert saved.error is None, saved.error
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await car.wait(60)
    runtime = hass.data["ford_triplog"][entry.entry_id]
    charges = await runtime["history"].get_all_charges()
    assert [c["end_soc"] for c in charges] == [97]


@pytest.mark.parametrize("ford_in_time", [True, False, None])
async def test_end_soc_after_a_top_up_while_preheating(hass, car, ford_in_time) -> None:
    """Live 1.1.2027: paused by the user at 39 %, charged to 100 %, a short
    top-up while preheating, unplugged at 98 %. Ended up as 98 %."""
    old = ford_last_charge(
        dt_util.parse_datetime("2026-12-12T11:46:00Z"),
        dt_util.parse_datetime("2026-12-12T15:58:00Z"),
        dt_util.parse_datetime("2026-12-12T16:10:00Z"), 22, 80, 42.0,
    )
    hass.states.async_set(LAST_CHARGE, "42.0", old)
    hass.states.async_set(PLUG, "DISCONNECTED")
    car.state["soc"] = 38
    entry, _runtime = await setup_vehicle(hass, car)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_LAST_CHARGE: LAST_CHARGE}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_set(PLUG, "CONNECTED")
    await hass.async_block_till_done()
    begin = dt_util.utcnow()
    await car.set(charging="IN_PROGRESS")
    await car.wait(300)
    await car.set(soc=39)
    await car.set(charging="STOPPED")
    await car.wait(4 * 3600)
    await car.set(charging="IN_PROGRESS")
    for soc in (60, 80, 100):
        await car.wait(3600)
        await car.set(soc=soc)
    await car.set(charging="COMPLETED")
    await car.wait(3 * 3600)
    await car.set(soc=97)  # preheating
    await car.set(charging="IN_PROGRESS")
    await car.wait(240)
    await car.set(soc=98)
    hass.states.async_set(PLUG, "DISCONNECTED")
    await car.set(charging="NOT_PLUGGED_IN")
    plug_out = dt_util.utcnow()
    ford = ford_last_charge(begin, plug_out, plug_out, 38, 98, 46.0)
    if ford_in_time:
        await car.wait(30)
        hass.states.async_set(LAST_CHARGE, "46.0", ford)
        await hass.async_block_till_done()
    await car.wait(400)
    if ford_in_time is False:
        hass.states.async_set(LAST_CHARGE, "46.0", ford)
        await hass.async_block_till_done()
        await car.wait(60)

    runtime = hass.data["ford_triplog"][entry.entry_id]
    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1, charges
    charge = charges[0]
    assert (charge["start_soc"], charge["end_soc"]) == (38, 100)
    assert charge["end_soc_source"] == "charging_completed"
    assert charge["fordpass_end_soc"] == (None if ford_in_time is None else 98)
