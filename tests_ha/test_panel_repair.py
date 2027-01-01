"""Panel repairs: correct trips and charges, with a change log and undo."""
from __future__ import annotations

import json
import sqlite3

import pytest
from homeassistant.helpers import entity_registry as er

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


class _Tracker:
    source_type = "ha_device_tracker"
    osrm_enabled = False
    osrm_url = ""
    osrm_match_radius = 25.0
    osrm_min_trip_distance_km = 3.0

    def _source_entities(self):
        return ["device_tracker.phone_a", "device_tracker.phone_b"]


class _State:
    def __init__(self, when, lat, lon, accuracy=8):
        from homeassistant.util import dt as dt_util

        self.last_updated = dt_util.parse_datetime(when)
        self.attributes = {"latitude": lat, "longitude": lon, "gps_accuracy": accuracy, "altitude": 420}


async def test_rebuild_route_from_recorder(hass, car, monkeypatch) -> None:
    from custom_components.ford_triplog import route_repair

    entry, runtime = await setup_vehicle(hass, car)
    runtime["route_tracker"] = _Tracker()
    storage = runtime["coordinator"].storage
    trip = _trip("20261218T170000", "2026-12-18T17:00:00+01:00", "2026-12-18T17:20:00+01:00",
                 (1000.0, 13.0 + 1000.0), (80, 76), HOME, UZNACH)
    assert await storage.save_trip(dict(trip))
    steps = 12
    trace = [
        _State(f"2026-12-18T16:{1 + index:02d}:00+00:00",
               HOME[0] + (UZNACH[0] - HOME[0]) * index / steps,
               HOME[1] + (UZNACH[1] - HOME[1]) * index / steps)
        for index in range(steps + 1)
    ]
    # No fix and a coarse position are left out.
    trace.insert(3, _State("2026-12-18T16:03:30+00:00", 47.0, 8.0, accuracy=0))
    trace.insert(5, _State("2026-12-18T16:04:30+00:00", 47.0, 8.0, accuracy=500))
    histories = {"device_tracker.phone_a": [], "device_tracker.phone_b": trace}
    requested = []

    async def _history(hass, entity_id, start, end):
        requested.append(entity_id)
        return histories[entity_id]

    monkeypatch.setattr(route_repair, "async_history_states", _history)

    found = await _repair(hass, entry, action="get_trip", trip_id=trip["trip_id"])
    assert found.result["route_sources"] == ["device_tracker.phone_a", "device_tracker.phone_b"]

    rebuilt = await _repair(hass, entry, action="rebuild_route", trip_id=trip["trip_id"])
    assert rebuilt.error is None, rebuilt.error
    assert rebuilt.result["entity_id"] == "device_tracker.phone_b"
    assert rebuilt.result["candidates"] == {"device_tracker.phone_a": 0, "device_tracker.phone_b": 13}
    route = _stored(storage.database.db_path, "routes", "trip_id", trip["trip_id"])
    assert route["source_type"] == "ha_recorder"
    assert all(point["latitude"] != 47.0 for point in route["points"])
    assert route["points"][1]["altitude"] == 420

    histories["device_tracker.phone_b"] = []
    missing = await _repair(hass, entry, action="rebuild_route", trip_id=trip["trip_id"])
    assert missing.error[0] == "no_trace"

    undone = await _repair(hass, entry, action="undo", log_id=rebuilt.result["log_id"])
    assert undone.error is None, undone.error
    assert _stored(storage.database.db_path, "routes", "trip_id", trip["trip_id"]) is None


async def test_saving_repairs_text_addresses(hass, car) -> None:
    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage

    async def _geocode(state):
        return {"display": "Bahnhofplatz, 8640 Rapperswil", "city": "Rapperswil"}

    runtime["coordinator"]._get_address = _geocode
    trip = _trip("20261219T115400", "2026-12-19T11:54:00+01:00", "2026-12-19T12:01:00+01:00",
                 (1000.0, 1003.0), (66, 66), UZNACH, HOME)
    # Written back as text by hand-made SQL.
    trip["end_address"] = '{"display":"74, 8863 {"display":"74'
    assert await storage.save_trip(dict(trip))

    saved = await _repair(hass, entry, action="update_trip", trip_id=trip["trip_id"], changes={})
    assert saved.error is None, saved.error
    data = _stored(storage.database.db_path, "trips", "trip_id", trip["trip_id"])
    assert data["end_address"] == {"display": "Bahnhofplatz, 8640 Rapperswil", "city": "Rapperswil"}
    assert data["start_address"] == {"display_name": "Start"}

    unchanged = await _repair(hass, entry, action="update_trip", trip_id=trip["trip_id"], changes={})
    assert unchanged.result["log_id"] is None


async def test_trip_maintenance_recalculate_and_delete(hass, car) -> None:
    from custom_components.ford_triplog.panel import async_repair_log

    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    db_path = storage.database.db_path
    trips = [
        _trip("20261201T070000", "2026-12-01T07:00:00+01:00", "2026-12-01T07:30:00+01:00",
              (1000.0, 1020.0), (80, 70), HOME, UZNACH),
        _trip("20261202T070000", "2026-12-02T07:00:00+01:00", "2026-12-02T07:30:00+01:00",
              (1020.0, 1040.0), (70, 60), UZNACH, HOME),
        _trip("20261210T070000", "2026-12-10T07:00:00+01:00", "2026-12-10T07:30:00+01:00",
              (1040.0, 1060.0), (60, 50), HOME, UZNACH),
    ]
    for trip in trips:
        assert await storage.save_trip(dict(trip))
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT INTO routes (vehicle_id, trip_id, data) VALUES (?, ?, ?)",
                   (storage.database.vehicle_id, trips[1]["trip_id"], json.dumps({"points": [1]})))

    # A PHEV recorded with 77 kWh instead of 8 kWh.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "trip_management"})
    assert result["step_id"] == "trip_management"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "trip_recalculate"})
    unconfirmed = await hass.config_entries.options.async_configure(
        result["flow_id"], {"end_date": "2026-12-05", "battery_capacity_kwh": 8, "confirm": False})
    assert unconfirmed["errors"] == {"base": "trip_confirmation_required"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"end_date": "2026-12-05", "battery_capacity_kwh": 8, "confirm": True})
    assert result["step_id"] == "trip_result"
    assert result["description_placeholders"]["trips"] == "2"
    await hass.async_block_till_done(wait_background_tasks=True)

    first = _stored(db_path, "trips", "trip_id", trips[0]["trip_id"])
    assert (first["battery_capacity_kwh"], first["energy_used_kwh"], first["consumption_kwh_100km"]) == (8.0, 0.8, 4.0)
    assert _stored(db_path, "trips", "trip_id", trips[2]["trip_id"])["battery_capacity_kwh"] == 77.0
    with sqlite3.connect(db_path) as db:
        temp = db.execute("SELECT start_outside_temp_c FROM trip_climate WHERE trip_id = ?",
                          (trips[0]["trip_id"],)).fetchone()
    assert temp == (4.0,)

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "trip_delete"})
    missing = await hass.config_entries.options.async_configure(
        result["flow_id"], {"start_date": "2026-12-02", "end_date": "2026-12-01", "confirm": True})
    assert missing["errors"] == {"base": "trip_invalid_range"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"start_date": "2026-12-02", "end_date": "2026-12-10", "confirm": True})
    assert result["description_placeholders"]["trips"] == "2"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _stored(db_path, "trips", "trip_id", trips[1]["trip_id"]) is None
    assert _stored(db_path, "routes", "trip_id", trips[1]["trip_id"]) is None

    log = await _call(hass, async_repair_log, type="ford_triplog/repair_log", entry_id=entry.entry_id)
    entries = log.result["entries"]
    assert [(item["action"], item["item_id"]) for item in entries] == [
        ("delete", "2026-12-02 – 2026-12-10"), ("recalculate", "… – 2026-12-05")]
    # Undo the deletion, then the recalculation: everything as before.
    for item in entries:
        undone = await _repair(hass, entry, action="undo", log_id=item["log_id"])
        assert undone.error is None, undone.error
    assert _stored(db_path, "routes", "trip_id", trips[1]["trip_id"]) == {"points": [1]}
    restored = _stored(db_path, "trips", "trip_id", trips[1]["trip_id"])
    assert restored["battery_capacity_kwh"] == 77.0
    assert _stored(db_path, "trips", "trip_id", trips[0]["trip_id"])["battery_capacity_kwh"] == 77.0


async def test_repaired_times_are_stored_in_local_time(hass, car) -> None:
    await hass.config.async_set_time_zone("Europe/Zurich")
    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    db_path = storage.database.db_path
    trip = _trip("20261201T003000", "2026-12-01T00:30:00+01:00", "2026-12-01T01:00:00+01:00",
                 (1000.0, 1020.0), (80, 70), HOME, UZNACH)
    assert await storage.save_trip(dict(trip))
    # The panel sends UTC; 23:40Z is 00:40 on 1 December, not November.
    saved = await _repair(hass, entry, action="update_trip", trip_id=trip["trip_id"],
                          changes={"start_time": "2026-11-30T23:40:00.000Z"})
    assert saved.error is None, saved.error
    data = _stored(db_path, "trips", "trip_id", trip["trip_id"])
    assert data["start_time"] == "2026-12-01T00:40:00+01:00"

    # Mixed offsets: 16:50Z is after 17:22+01:00 although its text is smaller.
    charge = _charge("20261221T172223", "2026-12-21T17:22:20+01:00", "2026-12-21T16:50:00+00:00",
                     5.0, 2.0, "manual")
    assert await storage.save_charge(dict(charge))
    noted = await _repair(hass, entry, action="update_charge", charge_id=charge["charge_id"],
                          changes={"notes": "ok"})
    assert noted.error is None, noted.error


def test_charging_end_uses_the_local_offset() -> None:
    from custom_components.ford_triplog.charging_duration import (
        charging_duration_seconds,
        charging_end_time,
    )

    charge = {
        "start_time": "2026-12-21T17:22:20+01:00", "end_time": "2026-12-22T06:36:13+01:00",
        "completion_time": "2026-12-21T22:01:21+00:00",
    }
    assert charging_end_time(charge) == "2026-12-21T23:01:21+01:00"
    assert charging_duration_seconds(charge) == 20341


async def test_panel_duration_after_fordpass_moved_the_end(hass, car) -> None:
    """The time until unplugging is not subtracted twice (live 26.12.2026)."""
    from custom_components.ford_triplog import statistics_views
    from custom_components.ford_triplog.charge import Charge
    from custom_components.ford_triplog.charging_duration import (
        charging_duration_seconds,
    )
    from custom_components.ford_triplog.panel import _charge_details

    _, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    charge = {
        **_charge("20261226T143052", "2026-12-26T14:30:49+01:00",
                  "2026-12-26T17:32:46+01:00", 30.0, 11.36, "home_tariff"),
        "completion_time": "2026-12-26T16:32:46+00:00",
        "detected_end_time": "2026-12-26T17:55:10+01:00",
        "pause_duration_seconds": 1341.0, "pause_count": 1,
    }
    assert await storage.save_charge(dict(charge))

    details = _charge_details(Charge.from_dict(charge))
    assert details["duration_seconds"] == 10917
    assert details["resume_count"] == 0

    import sqlite3
    with sqlite3.connect(storage.database.db_path) as db:
        rows = statistics_views.period_charges(
            db, storage.database.vehicle_id, "2026-12"
        )
    assert [charging_duration_seconds(row) for row in rows] == [10917]


async def test_sensors_show_a_repaired_charge(hass, car) -> None:
    """Live 1.1.2027: end SOC repaired to 100 %, the sensors kept 98 %."""
    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    charge = _charge("20261231T184458", "2026-12-31T18:44:58+01:00",
                     "2027-01-01T07:01:41+01:00", 46.0, 17.41, "home_tariff",
                     soc=(38, 98))
    await storage.save_charge(dict(charge))
    await storage.save_last_charge(dict(charge))
    runtime["history"].invalidate_sensor_data()
    runtime["coordinator"].notify_vehicle_data_updated()
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    sensor = registry.async_get_entity_id(
        "sensor", "ford_triplog", "ford_triplog_last_charge_end_soc"
    )
    assert float(hass.states.get(sensor).state) == 98

    result = await _repair(hass, entry, action="update_charge",
                           charge_id=charge["charge_id"], changes={"end_soc": 100})
    assert result.error is None, result.error
    await hass.async_block_till_done()
    assert float(hass.states.get(sensor).state) == 100
