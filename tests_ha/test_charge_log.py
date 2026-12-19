"""FordPass charge log: exact matching, recovery and idempotency.

The charge log ("Lade Log", FordPass ``etl`` sensor) lists the last charging
sessions with a stable ID. Fixture: a real charge log of a Ford Explorer EV
(anonymized: VIN and home location replaced).
"""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from homeassistant.util import dt as dt_util

from custom_components.ford_triplog.const import CONF_LAST_CHARGE

from .conftest import Car, setup_vehicle
from .test_last_charge_flow import LAST_CHARGE, PLUG, ford_last_charge

CHARGE_LOG = "sensor.test_car_etl"
FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "fordpass_charge_log_20261213.json").read_text(
        encoding="utf-8"
    )
)
REAL_ENTRIES = FIXTURE["etl"]


@pytest.fixture(autouse=True)
def fordpass_capabilities(monkeypatch):
    """Behave like a FordPass vehicle with plug sensor and charge log."""
    import custom_components.ford_triplog as component

    monkeypatch.setattr(
        component, "async_detect_vehicle_plug_entity", lambda hass, config, identity=None: PLUG
    )
    monkeypatch.setattr(
        component,
        "async_detect_vehicle_charge_log_entity",
        lambda hass, config, identity=None: CHARGE_LOG,
    )


def set_charge_log(hass, entries) -> None:
    hass.states.async_set(
        CHARGE_LOG, str(len(entries)), {"etl": entries, "friendly_name": "Lade Log"}
    )


def log_entry(entry_id, begin, end, plug_out, first_soc, last_soc, kwh):
    return {
        "id": entry_id,
        "deviceId": "WF0TESTVIN0000000",
        "eventType": "ChargeData",
        **ford_last_charge(begin, end, plug_out, first_soc, last_soc, kwh),
    }


async def charge_at_home(hass, car: Car, *, to_soc: int, plugged_after_minutes: int):
    """Plug in, charge, keep plugged, unplug. Returns begin, end, plug-out."""
    hass.states.async_set(PLUG, "CONNECTED")
    await hass.async_block_till_done()
    begin = dt_util.utcnow()
    await car.set(charging="IN_PROGRESS")
    start_soc = car.state["soc"]
    for step in (1, 2, 3):
        await car.wait(600)
        await car.set(soc=start_soc + round((to_soc - start_soc) * step / 3))
    end = dt_util.utcnow()
    await car.set(charging="COMPLETED")
    await car.wait(plugged_after_minutes * 60)
    hass.states.async_set(PLUG, "DISCONNECTED")
    await hass.async_block_till_done()
    return begin, end, dt_util.utcnow()


async def runtime_of(hass, entry):
    return hass.data["ford_triplog"][entry.entry_id]


# ---------------------------------------------------------------------------


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-13 13:40:00+00:00")
    return Car(hass, freezer)


async def test_charge_log_links_and_corrects_local_charge(hass, car) -> None:
    """A local-only charge gets FordPass data and the ID from the log."""
    set_charge_log(hass, [])
    hass.states.async_set(PLUG, "DISCONNECTED")
    car.state["soc"] = 74
    entry, runtime = await setup_vehicle(hass, car)

    begin, end, plug_out = await charge_at_home(hass, car, to_soc=80, plugged_after_minutes=19)
    await car.wait(60)
    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1, charges
    local = charges[0]
    assert local.get("fordpass_charge_id") is None
    assert local["energy_source"] != "ford_last_charge"

    new = log_entry(
        "6b1eacc37f2133f91e103c3d",
        begin - timedelta(seconds=2), end + timedelta(seconds=4),
        plug_out - timedelta(seconds=5), 74, 80, 4.0,
    )
    set_charge_log(hass, [new])
    await hass.async_block_till_done()
    await car.wait(10)

    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1, charges
    linked = charges[0]
    assert linked["charge_id"] == local["charge_id"]
    assert linked["fordpass_charge_id"] == "6b1eacc37f2133f91e103c3d"
    assert linked["energy_source"] == "ford_last_charge"
    assert linked["energy_added_kwh"] == pytest.approx(4.0)
    assert dt_util.parse_datetime(linked["start_time"]) == (begin - timedelta(seconds=2)).replace(microsecond=0)

    # Idempotent: the same log again and a restart change nothing.
    set_charge_log(hass, [dict(new, timeStamp="2026-12-13T16:00:00Z")])
    await hass.async_block_till_done()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await car.wait(10)
    runtime = await runtime_of(hass, entry)
    again = await runtime["history"].get_all_charges()
    assert [c["charge_id"] for c in again] == [local["charge_id"]]
    assert again[0]["fordpass_charge_id"] == "6b1eacc37f2133f91e103c3d"


async def test_charge_log_entry_during_wait_finalizes_with_fordpass_data(hass, car) -> None:
    """A new log entry within the 300 s wait counts like Last Charge."""
    old = log_entry(
        "6b1d8f995d1fcaf60100212c",
        dt_util.parse_datetime("2026-12-12T11:46:09Z"),
        dt_util.parse_datetime("2026-12-12T15:58:51Z"),
        dt_util.parse_datetime("2026-12-12T18:15:53Z"), 22, 80, 42.0,
    )
    hass.states.async_set(LAST_CHARGE, "42.0", {k: v for k, v in old.items() if k != "id"})
    set_charge_log(hass, [old])
    hass.states.async_set(PLUG, "DISCONNECTED")
    car.state["soc"] = 74
    entry, _ = await setup_vehicle(hass, car)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_LAST_CHARGE: LAST_CHARGE}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    runtime = await runtime_of(hass, entry)
    # Yesterday's charge is not in this archive; keep the test about today.
    before = await runtime["history"].get_all_charges()

    begin, end, plug_out = await charge_at_home(hass, car, to_soc=80, plugged_after_minutes=19)
    await car.wait(30)
    new = log_entry(
        "6b1eacc37f2133f91e103c3d",
        begin - timedelta(seconds=2), end + timedelta(seconds=4),
        plug_out - timedelta(seconds=5), 74, 80, 4.0,
    )
    set_charge_log(hass, [new, old])
    await hass.async_block_till_done()
    await car.wait(60)  # stabilization, well below the 300 s timeout

    charges = await runtime["history"].get_all_charges()
    today = [c for c in charges if c["charge_id"] not in {b["charge_id"] for b in before}]
    assert len(today) == 1, charges
    assert today[0]["fordpass_charge_id"] == "6b1eacc37f2133f91e103c3d"
    assert today[0]["energy_source"] == "ford_last_charge"


@pytest.fixture
def car_next_day(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-13 16:00:00+00:00")
    return Car(hass, freezer)


async def test_charge_log_recovers_recent_missed_sessions_only(hass, car_next_day) -> None:
    """Sessions of the last 7 days missing locally are recovered, older not."""
    car = car_next_day
    set_charge_log(hass, REAL_ENTRIES)
    hass.states.async_set(PLUG, "DISCONNECTED")
    entry, runtime = await setup_vehicle(hass, car)
    await car.wait(10)

    charges = await runtime["history"].get_all_charges()
    recovered = {c["fordpass_charge_id"]: c for c in charges}
    # Real log: 13.12., 12.12., 10.12. (home, AC) and 07.12. (DC) end within
    # 7 days of 13.12. 16:00 UTC; 04.12. and older are left alone.
    assert set(recovered) == {
        "6b1eacc37f2133f91e103c3d",
        "6b1d8f995d1fcaf60100212c",
        "6b1a3bdee00d303bb7e4e5ff",
        "6b1698e9e9b109412a573cc0",
    }
    assert recovered["6b1d8f995d1fcaf60100212c"]["energy_added_kwh"] == pytest.approx(42.0)
    assert recovered["6b1698e9e9b109412a573cc0"]["energy_added_kwh"] == pytest.approx(39.5)
    assert all(c["energy_source"] == "ford_last_charge" for c in charges)

    # Idempotent across restarts.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await car.wait(10)
    runtime = await runtime_of(hass, entry)
    again = await runtime["history"].get_all_charges()
    assert sorted(c["charge_id"] for c in again) == sorted(c["charge_id"] for c in charges)


def test_real_charge_log_fixture_is_anonymized() -> None:
    text = json.dumps(FIXTURE, ensure_ascii=False)
    for private in ("WF0RPBEF", "Schäfliwiese", "Schübelbach", "47.1756"):
        assert private not in text
    assert len({e["id"] for e in REAL_ENTRIES}) == 20


async def test_charge_log_links_paused_session_by_start_and_soc(hass, car_next_day) -> None:
    """Real case 9./10.11.: FordPass end = plug-out, 2 h after local completion.

    Start, SOC range and place match, so the ID is linked; no values change.
    """
    car = car_next_day
    entry_10_11 = next(e for e in REAL_ENTRIES if e["id"] == "6af2ae053fe91c9cb1486e30")
    set_charge_log(hass, [])
    entry, runtime = await setup_vehicle(hass, car)

    home = entry_10_11["location"]
    local = {
        "charge_id": "20261109T172542",
        "start_time": "2026-11-09T17:25:42.976149+01:00",
        "end_time": "2026-11-10T03:20:47.370068+00:00",
        "completion_time": "2026-11-10T03:20:47.370068+00:00",
        "start_soc": 19.0,
        "end_soc": 80.0,
        "energy_added_kwh": 45.5,
        "energy_source": "charging_status",
        "start_latitude": home["latitude"],
        "start_longitude": home["longitude"],
        "end_latitude": home["latitude"],
        "end_longitude": home["longitude"],
    }
    assert await runtime["storage"].save_charge(local)

    set_charge_log(hass, [entry_10_11])
    await hass.async_block_till_done()
    await car.wait(10)

    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1, charges
    linked = charges[0]
    assert linked["fordpass_charge_id"] == "6af2ae053fe91c9cb1486e30"
    # Link only: local values stay.
    assert linked["end_time"] == local["end_time"]
    assert linked["energy_added_kwh"] == pytest.approx(45.5)


async def test_charge_log_does_not_link_different_soc(hass, car_next_day) -> None:
    """Same start but a different SOC range is a different session."""
    car = car_next_day
    entry_10_11 = next(e for e in REAL_ENTRIES if e["id"] == "6af2ae053fe91c9cb1486e30")
    set_charge_log(hass, [])
    entry, runtime = await setup_vehicle(hass, car)
    home = entry_10_11["location"]
    assert await runtime["storage"].save_charge({
        "charge_id": "20261109T172542",
        "start_time": "2026-11-09T17:25:42+01:00",
        "end_time": "2026-11-10T03:20:47+00:00",
        "start_soc": 19.0,
        "end_soc": 60.0,
        "start_latitude": home["latitude"],
        "start_longitude": home["longitude"],
    })

    set_charge_log(hass, [entry_10_11])
    await hass.async_block_till_done()
    await car.wait(10)

    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1
    assert charges[0].get("fordpass_charge_id") is None
