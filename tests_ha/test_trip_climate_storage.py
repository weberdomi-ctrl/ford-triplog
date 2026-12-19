"""trip_climate table: column list, migration out of the trips JSON."""
from __future__ import annotations

import json
import sqlite3

from custom_components.ford_triplog import trip_climate_storage as storage
from custom_components.ford_triplog.trip import CLIMATE_FIELDS


def test_columns_match_trip_fields() -> None:
    assert set(storage.TRIP_CLIMATE_COLUMNS) == set(CLIMATE_FIELDS)


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE vehicles (vehicle_id INTEGER PRIMARY KEY)")
    db.execute("INSERT INTO vehicles VALUES (1), (5)")
    db.execute(
        "CREATE TABLE trips (vehicle_id INTEGER, trip_id TEXT, data TEXT, "
        "PRIMARY KEY (vehicle_id, trip_id))"
    )
    db.execute(
        "CREATE TABLE migration_state (migration_id TEXT PRIMARY KEY, "
        "completed_at TEXT NOT NULL)"
    )
    storage.ensure_table(db)
    return db


def test_migration_moves_values_once() -> None:
    db = _db()
    with_climate = {
        "trip_id": "a", "distance_km": 22.0,
        "start_outside_temp_c": 5.9, "end_outside_temp_c": 6.8,
        "preconditioned": True, "preconditioning_minutes": 16.2,
    }
    without = {"trip_id": "b", "distance_km": 31.0}
    db.execute("INSERT INTO trips VALUES (1, 'a', ?)", (json.dumps(with_climate),))
    db.execute("INSERT INTO trips VALUES (5, 'b', ?)", (json.dumps(without),))

    assert storage.migrate(db) == 1
    assert storage.migrate(db) == 0  # marker set

    data = json.loads(db.execute("SELECT data FROM trips WHERE trip_id='a'").fetchone()[0])
    assert data == {"trip_id": "a", "distance_km": 22.0}
    loaded = storage.load(db, 1)
    assert {k: v for k, v in loaded["a"].items() if v is not None} == {
        "start_outside_temp_c": 5.9, "end_outside_temp_c": 6.8,
        "preconditioned": True, "preconditioning_minutes": 16.2,
    }
    assert set(loaded["a"]) == set(storage.TRIP_CLIMATE_COLUMNS)
    assert storage.load(db, 5) == {}

    trips = [data]
    storage.attach(trips, loaded)
    assert trips[0]["preconditioned"] is True and trips[0]["distance_km"] == 22.0


def test_write_without_values_removes_row() -> None:
    db = _db()
    storage.write(db, 1, "a", {"start_outside_temp_c": 4.0})
    assert storage.load(db, 1, ["a"])["a"]["start_outside_temp_c"] == 4.0
    storage.write(db, 1, "a", {"start_outside_temp_c": None})
    assert storage.load(db, 1, ["a"]) == {}


def test_new_columns_are_added_to_existing_table() -> None:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE trip_climate (vehicle_id INTEGER, trip_id TEXT, start_outside_temp_c REAL)")
    storage.ensure_table(db)
    columns = {row[1] for row in db.execute("PRAGMA table_info(trip_climate)")}
    assert set(storage.TRIP_CLIMATE_COLUMNS) <= columns
