"""Charging power curve: recorded per charge, survives a restart, panel API."""
from __future__ import annotations

import pytest

from custom_components.ford_triplog.coordinator_charge_power import (
    charge_power_value,
    downsample_charge_power,
    summarize_charge_power,
)

from .conftest import Car, setup_vehicle
from .test_panel_zones import _Connection

POWER = "sensor.test_car_elvehchargingpower"


@pytest.fixture(autouse=True)
def fordpass_power(monkeypatch):
    """Behave like a FordPass vehicle with a charging power sensor."""
    import custom_components.ford_triplog as component

    monkeypatch.setattr(
        component,
        "async_detect_vehicle_charge_power_entity",
        lambda hass, config, identity=None: POWER,
    )


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-15 17:55:00+00:00")
    return Car(hass, freezer)


async def set_power(hass, kw) -> None:
    hass.states.async_set(POWER, str(kw), {"unit_of_measurement": "kW"})
    await hass.async_block_till_done()


async def charge_with_power(hass, car: Car, profile) -> None:
    """Charge; profile is a list of (minutes, kW, soc) steps."""
    await car.set(charging="IN_PROGRESS")
    for minutes, kw, soc in profile:
        await car.set(soc=soc)
        await set_power(hass, kw)
        await car.wait(minutes * 60)


async def charge_power_ws(hass, entry_id, charge_id):
    from custom_components.ford_triplog.panel import async_charge_power

    connection = _Connection()
    async_charge_power(
        hass, connection,
        {"id": 1, "type": "ford_triplog/logbook/charge_power",
         "entry_id": entry_id, "charge_id": charge_id},
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    return connection


def test_power_value_and_summary() -> None:
    from types import SimpleNamespace as S

    assert charge_power_value(S(state="-0.2", attributes={"unit_of_measurement": "kW"})) == 0.0
    assert charge_power_value(S(state="9800", attributes={"unit_of_measurement": "W"})) == 9.8
    assert charge_power_value(S(state="unavailable", attributes={})) is None
    assert charge_power_value(S(state="9999", attributes={"unit_of_measurement": "kW"})) is None

    # 1 h at 10 kW, 30 min at 5 kW, then 0: 12.5 kWh over 1.5 h charging.
    # Downsampling keeps the energy of the step function.
    long = [[i * 60, 10.0 if i < 300 else 5.0, 20 + i / 10] for i in range(400)]
    reduced = downsample_charge_power(long, 100)
    assert len(reduced) == 100
    assert summarize_charge_power(reduced)["power_energy_kwh"] == pytest.approx(
        summarize_charge_power(long)["power_energy_kwh"], rel=0.01
    )

    summary = summarize_charge_power([[0, 10.0, 25], [3600, 5.0, 60], [5400, 0.0, 80]])
    assert summary == {
        "power_peak_kw": 10.0,
        "power_average_kw": pytest.approx(8.33, abs=0.01),
        "power_energy_kwh": 12.5,
        "power_sample_count": 3,
    }


async def test_charging_curve_is_recorded_and_summarized(hass, car) -> None:
    car.state["soc"] = 25
    await set_power(hass, 0)
    entry, runtime = await setup_vehicle(hass, car)

    await charge_with_power(hass, car, [
        (1, -0.2, 25), (60, 10.1, 26), (60, 9.9, 39), (30, 10.2, 52), (10, 0.0, 58),
    ])
    await car.set(charging="COMPLETE")
    await car.wait(400)  # past the FordPass wait

    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1, charges
    charge = charges[0]
    # The summary is not in the charge JSON but in charge_power_curves.
    assert "power_peak_kw" not in charge
    database = runtime["coordinator"].storage.database
    summary = (await database.load_charge_power_summaries())[charge["charge_id"]]
    assert summary["status"] == "completed"
    assert summary["power_peak_kw"] == 10.2
    # 60' 10.1 + 60' 9.9 + 30' 10.2 = 25.1 kWh; the -0.2 start counts as 0.
    assert summary["power_energy_kwh"] == pytest.approx(25.1, abs=0.05)
    assert summary["power_average_kw"] == pytest.approx(10.04, abs=0.05)
    assert summary["power_sample_count"] == 5

    # One row per sample through the view.
    import sqlite3
    with sqlite3.connect(database.db_path) as db:
        samples = db.execute(
            "SELECT sample_index, power_kw, soc FROM v_charge_power_samples "
            "WHERE charge_id = ? ORDER BY sample_index", (charge["charge_id"],)
        ).fetchall()
        stored = db.execute("SELECT data FROM charge_power_curves").fetchone()[0]
    assert [row[1] for row in samples] == [0.0, 10.1, 9.9, 10.2, 0.0]
    assert samples[1] == (1, 10.1, 26)
    assert "power_peak_kw" not in stored and "status" not in stored

    ws = await charge_power_ws(hass, entry.entry_id, charge["charge_id"])
    assert ws.error is None, ws.error
    assert ws.result["status"] == "completed"
    assert [s[1] for s in ws.result["samples"]] == [0.0, 10.1, 9.9, 10.2, 0.0]
    assert ws.result["samples"][1][2] == 26

    # Last charge sensor: summary plus a reduced curve, not recorded.
    from homeassistant.helpers import entity_registry as er
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", "ford_triplog", "ford_triplog_last_charge"
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    assert state.attributes["power_peak_kw"] == 10.2
    assert state.attributes["power_sample_count"] == 5
    assert [p[1] for p in state.attributes["power_curve"]] == [0.0, 10.1, 9.9, 10.2, 0.0]
    from custom_components.ford_triplog.sensor import FordTriplogLastChargeSensor
    assert "power_curve" in FordTriplogLastChargeSensor._unrecorded_attributes

    # Panel charge row: details for the expandable section.
    from custom_components.ford_triplog.panel import async_logbook
    connection = _Connection()
    async_logbook(hass, connection, {
        "id": 2, "type": "ford_triplog/logbook", "entry_id": entry.entry_id,
        "date": charge["start_time"][:10],
    })
    await hass.async_block_till_done(wait_background_tasks=True)
    assert connection.error is None, connection.error
    rows = [r for r in connection.result["rows"] if r["type"] == "charge"]
    assert len(rows) == 1, rows
    row = rows[0]
    assert (row["start_soc"], row["end_soc"], row["soc_added"]) == (25, 58, 33)
    assert row["end_time"] and row["duration_seconds"] > 0
    assert row["power_peak_kw"] == 10.2 and row["has_power_curve"] is True
    assert "energy_source" in row and "provider" in row

    missing = await charge_power_ws(hass, entry.entry_id, "19990101T000000")
    assert missing.error and missing.error[0] == "not_found"


async def test_curve_survives_restart_during_charge(hass, car) -> None:
    car.state["soc"] = 25
    await set_power(hass, 0)
    entry, runtime = await setup_vehicle(hass, car)

    await charge_with_power(hass, car, [(5, 9.8, 26), (5, 10.1, 27)])
    charge_id = runtime["coordinator"].current_charge.charge_id

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    runtime = hass.data["ford_triplog"][entry.entry_id]
    coordinator = runtime["coordinator"]
    assert coordinator.current_charge.charge_id == charge_id

    live = await charge_power_ws(hass, entry.entry_id, charge_id)
    assert live.error is None, live.error
    # 0 kW at the start (sensor not yet updated), then the two steps.
    assert [s[1] for s in live.result["samples"]] == [0.0, 9.8, 10.1]

    # FordPass keeps reporting while charging; the next update resumes the
    # charge after the restart (as live on 15.12.).
    await car.set(soc=28)
    await set_power(hass, 0.0)
    await car.set(charging="COMPLETE")
    await car.wait(400)
    charges = await runtime["history"].get_all_charges()
    summaries = await coordinator.storage.database.load_charge_power_summaries()
    assert summaries[charge_id]["power_sample_count"] == 4
    assert summaries[charge_id]["power_peak_kw"] == 10.1


async def test_no_power_sensor_no_curve(hass, car, monkeypatch) -> None:
    import custom_components.ford_triplog as component

    monkeypatch.setattr(
        component, "async_detect_vehicle_charge_power_entity",
        lambda hass, config, identity=None: None,
    )
    entry, runtime = await setup_vehicle(hass, car)
    await charge_with_power(hass, car, [(30, 10.0, 60)])
    await car.set(charging="COMPLETE")
    await car.wait(400)
    charges = await runtime["history"].get_all_charges()
    assert len(charges) == 1
    assert await runtime["coordinator"].storage.database.load_charge_power_summaries() == {}


def test_charge_details_exclude_pauses() -> None:
    """Evening charge, topped up while preconditioning next morning."""
    from custom_components.ford_triplog.charge import Charge
    from custom_components.ford_triplog.panel import _charge_details

    charge = Charge.from_dict({
        "charge_id": "20261215T185556",
        "start_time": "2026-12-15T18:55:53+01:00",
        "completion_time": "2026-12-16T11:25:59+01:00",
        "end_time": "2026-12-16T11:28:15+01:00",
        "start_soc": 27, "end_soc": 80,
        "pause_duration_seconds": 12 * 3600 + 20 * 60,
        # Paused at 22:46 (resumed when preconditioning) and at 11:25 (open
        # until unplugged).
        "pause_count": 2,
        "pause_started_at": "2026-12-16T11:25:59+01:00",
    })
    details = _charge_details(charge)
    # 16 h 30 min from start to last transfer, minus 12 h 20 min pause.
    assert details["duration_seconds"] == 16 * 3600 + 30 * 60 + 6 - (12 * 3600 + 20 * 60)
    assert details["resume_count"] == 1
    assert details["soc_added"] == 53
    assert details["plug_out_time"] is None  # unplugged 2 min after stop


def test_charge_details_overnight_with_one_interruption() -> None:
    """Live 21.12.2026: stopped at 80 %, went on to 100 %, unplugged next morning.

    The closed pause total contains the night; the panel showed 0 min and
    2 interruptions.
    """
    from custom_components.ford_triplog.charge import Charge
    from custom_components.ford_triplog.panel import _charge_details

    data = {
        "charge_id": "20261221T172223",
        "start_time": "2026-12-21T17:22:20+01:00",
        "completion_time": "2026-12-21T22:01:21+00:00",
        "end_time": "2026-12-22T06:36:13+01:00",
        "pause_duration_seconds": 29999.0,
        "pause_count": 2, "charging_resume_count": 1,
    }
    details = _charge_details(Charge.from_dict(data))
    assert details["duration_seconds"] == 4 * 3600 + 53 * 60 + 54
    assert details["resume_count"] == 1
    assert details["plug_out_time"] == "2026-12-22T06:36:13+01:00"

    # One stop, unplugged next morning: no interruption.
    single = {**data, "pause_duration_seconds": 27292.0, "pause_count": 1, "charging_resume_count": 0}
    details = _charge_details(Charge.from_dict(single))
    assert details["duration_seconds"] == 5 * 3600 + 39 * 60 + 1
    assert details["resume_count"] == 0


async def test_curve_is_closed_when_zero_kw_arrives_too_late(hass, car) -> None:
    """Live 18.12.2026: no 0 kW update before unplugging; energy was short."""
    car.state["soc"] = 28
    await set_power(hass, 0)
    entry, runtime = await setup_vehicle(hass, car)

    await charge_with_power(hass, car, [(1, 68.0, 29), (30, 66.0, 40)])
    # The transfer stops; the power sensor still shows 66 kW.
    await car.set(charging="COMPLETED", soc=51)
    await car.wait(400)

    database = runtime["coordinator"].storage.database
    charge_id = (await runtime["history"].get_all_charges())[0]["charge_id"]
    summary = (await database.load_charge_power_summaries())[charge_id]
    curve = await database.load_charge_power_curve(charge_id)
    assert curve["samples"][-1][1] == 0.0
    # 1 min at 68 kW + 30 min at 66 kW = 34.1 kWh, not just the first minute.
    assert summary["power_energy_kwh"] == pytest.approx(34.1, abs=0.6)


async def test_curve_energy_replaces_the_soc_estimate(hass, car) -> None:
    """A vehicle without its own energy value (JAC) uses the curve energy.

    Shape of a real AC charge: about 9.6 kW for 3 h 26 min, 33 kWh.
    """
    car.state["soc"] = 11
    await set_power(hass, 0)
    _, runtime = await setup_vehicle(hass, car)

    await charge_with_power(hass, car, [
        (24, 0.0, 11), (60, 9.4, 12), (60, 9.6, 32), (60, 9.65, 52),
        (26, 9.7, 72), (5, 0.0, 80),
    ])
    # The JAC reports COMPLETED briefly and then NONE.
    await car.set(charging="COMPLETED")
    await car.wait(20)
    await car.set(charging="NONE")
    await car.wait(400)

    charge = (await runtime["history"].get_all_charges())[0]
    assert charge["energy_source"] == "power_curve"
    assert charge["energy_added_kwh"] == pytest.approx(32.85, abs=0.1)
    summary = (
        await runtime["coordinator"].storage.database.load_charge_power_summaries()
    )[charge["charge_id"]]
    # Waiting at 0 kW does not lower the average.
    assert summary["power_average_kw"] == pytest.approx(9.57, abs=0.05)
