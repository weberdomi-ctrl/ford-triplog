"""Panel repairs: correct trips and charges, with a change log and undo."""
from __future__ import annotations

import json
import sqlite3

import pytest

from .conftest import HOME, UZNACH, Car, setup_vehicle
from .test_panel_zones import _Connection


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-19 10:00:00+00:00")
    return Car(hass, freezer)


def _trip(trip_id, start, end, odo, soc, start_pos, end_pos):
    return {
        "trip_id": trip_id, "start_time": start, "end_time": end,
        "start_odometer": odo[0], "end_odometer": odo[1],
        "start_soc": soc[0], "end_soc": soc[1],
        "start_latitude": start_pos[0], "start_longitude": start_pos[1],
        "end_latitude": end_pos[0], "end_longitude": end_pos[1],
        "start_address": {"display_name": "Start"}, "end_address": {"display_name": "End"},
        "distance_km": round(odo[1] - odo[0], 1), "battery_capacity_kwh": 77.0,
        "start_outside_temp_c": 4.0, "end_outside_temp_c": 6.0,
        "start_elevation_m": 410.0, "end_elevation_m": 420.0,
        "version": "2.8.0",
    }


def _charge(charge_id, start, end, kwh, cost, source, *, billed=None, soc=(40, 80), position=HOME):
    return {
        "charge_id": charge_id, "start_time": start, "end_time": end,
        "start_soc": soc[0], "end_soc": soc[1], "energy_added_kwh": kwh,
        "energy_billed_kwh": billed, "cost_total": cost, "currency": "CHF",
        "cost_source": source, "charging_type": "DC_FAST",
        "start_latitude": position[0], "start_longitude": position[1],
        "charging_site_name": "Wrong site",
    }


async def _call(hass, handler, **msg):
    connection = _Connection()
    handler(hass, connection, {"id": 1, **msg})
    await hass.async_block_till_done(wait_background_tasks=True)
    return connection


async def _repair(hass, entry, **msg):
    from custom_components.ford_triplog.panel import async_repair

    return await _call(hass, async_repair, type="ford_triplog/repair", entry_id=entry.entry_id, **msg)


def _stored(db_path, table, key, item_id):
    with sqlite3.connect(db_path) as db:
        row = db.execute(f"SELECT data FROM {table} WHERE {key} = ?", (item_id,)).fetchone()
    return json.loads(row[0]) if row else None


async def test_trip_repairs_and_undo(hass, car) -> None:
    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    db_path = storage.database.db_path

    async def _no_address(state):
        return {"display_name": f"Pin {state['latitude']:.2f}"}

    runtime["coordinator"]._get_address = _no_address
    first = _trip("20261218T070000", "2026-12-18T07:00:00+01:00", "2026-12-18T07:30:00+01:00",
                  (1000.0, 1020.0), (80, 76), HOME, UZNACH)
    # FordPass reported a stale start: the trip starts at home instead of Uznach.
    second = _trip("20261218T170000", "2026-12-18T17:00:00+01:00", "2026-12-18T17:30:00+01:00",
                   (1020.0, 1040.0), (76, 70), HOME, HOME)
    for trip in (first, second):
        assert await storage.save_trip(dict(trip))
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT INTO routes (vehicle_id, trip_id, data) VALUES (?, ?, ?)",
                   (storage.database.vehicle_id, second["trip_id"], json.dumps({"type": "FeatureCollection"})))

    copied = await _repair(hass, entry, action="copy_endpoint", trip_id=second["trip_id"],
                           endpoint="start", source="previous")
    assert copied.error is None, copied.error
    data = _stored(db_path, "trips", "trip_id", second["trip_id"])
    assert (data["start_latitude"], data["start_longitude"]) == UZNACH
    assert data["start_address"] == {"display_name": "End"}
    assert data["version"] == "2.8.0"

    changed = await _repair(hass, entry, action="update_trip", trip_id=second["trip_id"],
                            changes={"end_odometer": 1050, "end_soc": 66})
    assert changed.error is None, changed.error
    data = _stored(db_path, "trips", "trip_id", second["trip_id"])
    assert data["distance_km"] == 30.0
    assert data["soc_used"] == 10.0
    assert data["energy_used_kwh"] == 7.7
    assert data["consumption_kwh_100km"] == 25.7

    moved = await _repair(hass, entry, action="update_trip", trip_id=second["trip_id"],
                          changes={"end_latitude": 47.30, "end_longitude": 8.70})
    assert moved.error is None, moved.error
    data = _stored(db_path, "trips", "trip_id", second["trip_id"])
    assert data["end_address"] == {"display_name": "Pin 47.30"}

    invalid = await _repair(hass, entry, action="update_trip", trip_id=second["trip_id"],
                            changes={"trip_id": "x"})
    assert invalid.error[0] == "invalid_field"

    deleted = await _repair(hass, entry, action="delete_trip", trip_id=second["trip_id"])
    assert deleted.error is None, deleted.error
    assert _stored(db_path, "trips", "trip_id", second["trip_id"]) is None
    assert _stored(db_path, "routes", "trip_id", second["trip_id"]) is None

    from custom_components.ford_triplog.panel import async_repair_log

    log = await _call(hass, async_repair_log, type="ford_triplog/repair_log", entry_id=entry.entry_id)
    entries = log.result["entries"]
    assert [item["action"] for item in entries] == ["delete", "update", "update", "copy_start"]

    # Only the latest repair can be undone while later ones still stand.
    blocked = await _repair(hass, entry, action="undo", log_id=entries[1]["log_id"])
    assert blocked.error[0] == "changed_since"
    for item in entries:
        undone = await _repair(hass, entry, action="undo", log_id=item["log_id"])
        assert undone.error is None, undone.error
    data = _stored(db_path, "trips", "trip_id", second["trip_id"])
    assert (data["start_latitude"], data["start_longitude"]) == HOME
    assert data["end_odometer"] == 1040.0
    assert _stored(db_path, "routes", "trip_id", second["trip_id"]) == {"type": "FeatureCollection"}
    with sqlite3.connect(db_path) as db:
        temp = db.execute("SELECT start_outside_temp_c FROM trip_climate WHERE trip_id = ?",
                          (second["trip_id"],)).fetchone()
    assert temp == (4.0,)
    again = await _repair(hass, entry, action="undo", log_id=entries[0]["log_id"])
    assert again.error[0] == "already_undone"


async def test_charge_repairs_merge_and_undo(hass, car) -> None:
    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    db_path = storage.database.db_path
    runtime["coordinator"]._get_address = lambda state: _address(state)

    main = _charge("20261216T184900", "2026-12-16T18:49:00+01:00", "2026-12-16T19:05:00+01:00",
                   18.2, 6.5, "ocr", billed=19.0, soc=(55, 80))
    # The blocking fee arrived as a second short session.
    fee = _charge("20261216T190600", "2026-12-16T19:06:00+01:00", "2026-12-16T19:20:00+01:00",
                  0.0, 2.0, "ocr", soc=(80, 80))
    for charge in (main, fee):
        assert await storage.save_charge(dict(charge))

    edited = await _repair(hass, entry, action="update_charge", charge_id=main["charge_id"],
                           changes={"cost_total": 7.1})
    assert edited.error is None, edited.error
    data = _stored(db_path, "charges", "charge_id", main["charge_id"])
    assert data["cost_total"] == 7.1
    assert data["cost_source"] == "manual"

    moved = await _repair(hass, entry, action="update_charge", charge_id=main["charge_id"],
                          changes={"start_latitude": UZNACH[0], "start_longitude": UZNACH[1]})
    assert moved.error is None, moved.error
    data = _stored(db_path, "charges", "charge_id", main["charge_id"])
    assert data["charging_site_name"] != "Wrong site"
    assert data["start_address"] == {"display_name": "Uznach"}
    assert data["cost_total"] == 7.1

    merged = await _repair(hass, entry, action="merge_charges", charge_id=main["charge_id"],
                           other_id=fee["charge_id"])
    assert merged.error is None, merged.error
    data = _stored(db_path, "charges", "charge_id", main["charge_id"])
    assert data["end_time"] == fee["end_time"]
    assert data["other_cost"] == 2.0
    assert data["cost_total"] == pytest.approx(9.1)
    assert _stored(db_path, "charges", "charge_id", fee["charge_id"]) is None

    undone = await _repair(hass, entry, action="undo", log_id=merged.result["log_id"])
    assert undone.error is None, undone.error
    assert _stored(db_path, "charges", "charge_id", fee["charge_id"])["cost_total"] == 2.0
    assert _stored(db_path, "charges", "charge_id", main["charge_id"])["end_time"] == main["end_time"]

    deleted = await _repair(hass, entry, action="delete_charge", charge_id=fee["charge_id"])
    assert deleted.error is None, deleted.error
    assert _stored(db_path, "charges", "charge_id", fee["charge_id"]) is None
    missing = await _repair(hass, entry, action="delete_charge", charge_id="nope")
    assert missing.error[0] == "not_found"


async def _address(state):
    return {"display_name": "Uznach"}


async def test_repair_get_returns_stored_values(hass, car) -> None:
    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    trip = _trip("20261218T070000", "2026-12-18T07:00:00+01:00", "2026-12-18T07:30:00+01:00",
                 (1000.0, 1020.0), (80, 76), HOME, UZNACH)
    assert await storage.save_trip(dict(trip))
    found = await _repair(hass, entry, action="get_trip", trip_id=trip["trip_id"])
    assert found.error is None, found.error
    assert found.result["data"]["end_odometer"] == 1020.0
    assert found.result["data"]["start_outside_temp_c"] == 4.0
    missing = await _repair(hass, entry, action="get_charge", charge_id="nope")
    assert missing.error[0] == "not_found"
