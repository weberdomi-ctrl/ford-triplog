"""SQLite storage of the trip climate context in its own table.

New features store their values in columns instead of the JSON ``data`` of
the trips table. The trip climate (outside temperature, preconditioning,
elevation) lives in ``trip_climate``: one row per trip, one column per value.

Readers of the trips table merge the row back into the trip dictionary, so
the rest of the integration keeps working with one trip dict. Writers split
the climate values off before the trip JSON is stored.

All functions here are synchronous and take an open sqlite3 connection; they
run inside the database executor jobs.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

_LOGGER = logging.getLogger(__name__)

# Column name -> SQLite type. Must match trip.CLIMATE_FIELDS (tested).
TRIP_CLIMATE_COLUMNS: dict[str, str] = {
    "start_outside_temp_c": "REAL",
    "end_outside_temp_c": "REAL",
    "avg_outside_temp_c": "REAL",
    "outside_temp_change_c": "REAL",
    "outside_temp_source": "TEXT",
    "end_outside_temp_source": "TEXT",
    "start_plug_connected": "INTEGER",
    "unplugged_minutes_before_start": "REAL",
    "preconditioned": "INTEGER",
    "preconditioning_minutes": "REAL",
    "preconditioning_on_grid": "INTEGER",
    "preconditioning_running_at_start": "INTEGER",
    "preconditioning_remaining_minutes": "REAL",
    "start_elevation_m": "REAL",
    "end_elevation_m": "REAL",
    "elevation_change_m": "REAL",
}
_BOOLEAN_COLUMNS = {
    name for name, kind in TRIP_CLIMATE_COLUMNS.items() if kind == "INTEGER"
}
MIGRATION_ID = "trip_climate_columns_v1"


def ensure_table(db: sqlite3.Connection) -> None:
    """Create the table and add columns introduced by later versions."""

    columns = ",\n".join(
        f"    {name} {kind}" for name, kind in TRIP_CLIMATE_COLUMNS.items()
    )
    db.execute(
        f"""
        CREATE TABLE IF NOT EXISTS trip_climate (
            vehicle_id INTEGER NOT NULL DEFAULT 1,
            trip_id TEXT NOT NULL,
{columns},
            PRIMARY KEY (vehicle_id, trip_id),
            FOREIGN KEY (vehicle_id) REFERENCES vehicles(vehicle_id)
        )
        """
    )
    existing = {row[1] for row in db.execute("PRAGMA table_info(trip_climate)")}
    for name, kind in TRIP_CLIMATE_COLUMNS.items():
        if name not in existing:
            db.execute(f"ALTER TABLE trip_climate ADD COLUMN {name} {kind}")


def split(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (trip data without climate values, climate values)."""

    trip = dict(data)
    climate = {
        name: trip.pop(name) for name in TRIP_CLIMATE_COLUMNS if name in trip
    }
    return trip, climate


def _to_column(name: str, value: Any) -> Any:
    if value is None:
        return None
    if name in _BOOLEAN_COLUMNS:
        return 1 if value else 0
    return value


def write(
    db: sqlite3.Connection,
    vehicle_id: int,
    trip_id: str,
    climate: dict[str, Any],
) -> None:
    """Insert, replace or remove the climate row of one trip."""

    if not any(value is not None for value in climate.values()):
        db.execute(
            "DELETE FROM trip_climate WHERE vehicle_id = ? AND trip_id = ?",
            (vehicle_id, trip_id),
        )
        return
    names = list(TRIP_CLIMATE_COLUMNS)
    db.execute(
        f"INSERT OR REPLACE INTO trip_climate (vehicle_id, trip_id, "
        f"{', '.join(names)}) VALUES ({', '.join('?' for _ in range(len(names) + 2))})",
        (
            vehicle_id,
            trip_id,
            *(_to_column(name, climate.get(name)) for name in names),
        ),
    )


def _from_row(row: sqlite3.Row | tuple, names: list[str]) -> dict[str, Any]:
    # All columns, None included: a trip with a climate row has every key,
    # like trips written with Trip.to_dict().
    return {
        name: (bool(value) if name in _BOOLEAN_COLUMNS and value is not None else value)
        for name, value in zip(names, row)
    }


def load(
    db: sqlite3.Connection,
    vehicle_id: int,
    trip_ids: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return trip_id -> climate values for one vehicle."""

    names = list(TRIP_CLIMATE_COLUMNS)
    query = (
        f"SELECT trip_id, {', '.join(names)} FROM trip_climate "
        "WHERE vehicle_id = ?"
    )
    params: list[Any] = [vehicle_id]
    if trip_ids is not None:
        if not trip_ids:
            return {}
        query += f" AND trip_id IN ({', '.join('?' for _ in trip_ids)})"
        params.extend(trip_ids)
    return {
        str(row[0]): _from_row(row[1:], names)
        for row in db.execute(query, params)
    }


def attach(trips: list[dict[str, Any]], climate: dict[str, dict[str, Any]]) -> None:
    """Merge climate rows into trip dicts (in place)."""

    for trip in trips:
        values = climate.get(str(trip.get("trip_id")))
        if values:
            trip.update(values)


def migrate(db: sqlite3.Connection) -> int:
    """Move climate values from the trips JSON into trip_climate.

    Runs once (migration marker). Trips are rewritten in the same
    transaction, so the values are never lost or doubled.
    """

    if db.execute(
        "SELECT 1 FROM migration_state WHERE migration_id = ?", (MIGRATION_ID,)
    ).fetchone():
        return 0

    moved = 0
    condition = " OR ".join(
        f"json_type(data, '$.{name}') IS NOT NULL" for name in TRIP_CLIMATE_COLUMNS
    )
    rows = db.execute(
        f"SELECT vehicle_id, trip_id, data FROM trips WHERE {condition}"
    ).fetchall()
    for vehicle_id, trip_id, payload in rows:
        try:
            data = json.loads(payload)
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        trip, climate = split(data)
        write(db, vehicle_id, str(trip_id), climate)
        db.execute(
            "UPDATE trips SET data = ? WHERE vehicle_id = ? AND trip_id = ?",
            (json.dumps(trip, ensure_ascii=False), vehicle_id, trip_id),
        )
        moved += 1
    db.execute(
        "INSERT OR REPLACE INTO migration_state (migration_id, completed_at) "
        "VALUES (?, datetime('now'))",
        (MIGRATION_ID,),
    )
    if moved:
        _LOGGER.info(
            "Moved trip climate values of %s trips into trip_climate", moved
        )
    return moved
