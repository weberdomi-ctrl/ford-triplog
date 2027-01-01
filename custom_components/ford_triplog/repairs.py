"""Repair stored trips and charges, with a change log and undo.

Wrong values happen: FordPass reports a stale parking position, a charge is
recorded twice, a receipt arrives as a separate session. Instead of SQL by
hand, the panel offers repairs. Every change keeps the previous state of all
touched rows in ``repair_log`` (trip or charge JSON, its ``trip_climate``
row, its route), so it can be undone from the panel.

Derived values are recalculated like for a live trip or charge: distance,
duration, energy and consumption via ``Trip``, losses and costs via
``Charge`` and the charging cost calculator. Statistics and the journeys of
the affected days are rebuilt afterwards.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date
from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from . import route_repair, trip_climate_storage
from .charge import Charge
from .trip import Trip

_LOGGER = logging.getLogger(__name__)

# Fields a user may change; everything else is derived or technical.
TRIP_FIELDS = {
    "start_time", "end_time", "start_odometer", "end_odometer",
    "start_soc", "end_soc", "start_latitude", "start_longitude",
    "end_latitude", "end_longitude", "start_address", "end_address",
    "notes",
}
CHARGE_FIELDS = {
    "start_time", "end_time", "start_soc", "end_soc", "energy_added_kwh",
    "energy_billed_kwh", "cost_total", "currency", "start_latitude",
    "start_longitude", "start_address", "notes", "include_in_statistics",
}
ENDPOINT_KEYS = ("latitude", "longitude", "address")


class RepairError(HomeAssistantError):
    """A repair that cannot be done; ``code`` is shown in the panel."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def ensure_table(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS repair_log (
            log_id INTEGER PRIMARY KEY AUTOINCREMENT,
            vehicle_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            item_id TEXT NOT NULL,
            action TEXT NOT NULL,
            summary TEXT,
            snapshot TEXT NOT NULL,
            result TEXT,
            created_at TEXT NOT NULL,
            undone_at TEXT
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_repair_log_vehicle "
        "ON repair_log (vehicle_id, created_at)"
    )


def repaired_charge_ids(db_path: str, vehicle_id: int) -> set[str]:
    """IDs of charges changed by the user (repair log, not undone)."""
    with sqlite3.connect(db_path) as db:
        ensure_table(db)
        rows = db.execute(
            "SELECT DISTINCT item_id FROM repair_log WHERE vehicle_id = ? "
            "AND kind = 'charge' AND undone_at IS NULL",
            (vehicle_id,),
        ).fetchall()
    return {row[0] for row in rows}


# --- raw rows -----------------------------------------------------------

def _row(db: sqlite3.Connection, table: str, key: str, vehicle_id: int, item_id: str):
    row = db.execute(
        f"SELECT data FROM {table} WHERE vehicle_id = ? AND {key} = ?",
        (vehicle_id, item_id),
    ).fetchone()
    return json.loads(row[0]) if row else None


def snapshot_trip(
    db: sqlite3.Connection, vehicle_id: int, trip_id: str, *, with_route: bool = True,
) -> dict | None:
    data = _row(db, "trips", "trip_id", vehicle_id, trip_id)
    if data is None:
        return None
    climate = trip_climate_storage.load(db, vehicle_id, [trip_id]).get(trip_id)
    item = {"kind": "trip", "id": trip_id, "data": data, "climate": climate}
    if with_route:
        # Recalculations leave the route alone and keep it out of the log.
        item["route"] = _row(db, "routes", "trip_id", vehicle_id, trip_id)
    return item


def snapshot_charge(db: sqlite3.Connection, vehicle_id: int, charge_id: str) -> dict | None:
    data = _row(db, "charges", "charge_id", vehicle_id, charge_id)
    if data is None:
        return None
    return {"kind": "charge", "id": charge_id, "data": data}


def _restore(db: sqlite3.Connection, vehicle_id: int, item: dict) -> None:
    """Write a snapshot back; a snapshot without data deletes the row."""
    if item["kind"] == "trip":
        trip_id = item["id"]
        if item.get("data") is None:
            _delete_trip_rows(db, vehicle_id, trip_id)
            return
        db.execute(
            "INSERT OR REPLACE INTO trips (vehicle_id, trip_id, data) VALUES (?, ?, ?)",
            (vehicle_id, trip_id, json.dumps(item["data"], ensure_ascii=False)),
        )
        trip_climate_storage.write(db, vehicle_id, trip_id, item.get("climate") or {})
        if "route" not in item:
            return
        if item.get("route") is not None:
            db.execute(
                "INSERT OR REPLACE INTO routes (vehicle_id, trip_id, data) VALUES (?, ?, ?)",
                (vehicle_id, trip_id, json.dumps(item["route"], ensure_ascii=False)),
            )
        else:
            db.execute("DELETE FROM routes WHERE vehicle_id = ? AND trip_id = ?", (vehicle_id, trip_id))
    else:
        charge_id = item["id"]
        if item.get("data") is None:
            db.execute("DELETE FROM charges WHERE vehicle_id = ? AND charge_id = ?", (vehicle_id, charge_id))
            return
        db.execute(
            "INSERT OR REPLACE INTO charges (vehicle_id, charge_id, data) VALUES (?, ?, ?)",
            (vehicle_id, charge_id, json.dumps(item["data"], ensure_ascii=False)),
        )


def _delete_trip_rows(db: sqlite3.Connection, vehicle_id: int, trip_id: str) -> None:
    for table in ("trips", "trip_climate", "routes"):
        db.execute(f"DELETE FROM {table} WHERE vehicle_id = ? AND trip_id = ?", (vehicle_id, trip_id))


def _write_trip(db: sqlite3.Connection, vehicle_id: int, data: dict) -> None:
    trip_data, climate = trip_climate_storage.split(dict(data))
    db.execute(
        "INSERT OR REPLACE INTO trips (vehicle_id, trip_id, data) VALUES (?, ?, ?)",
        (vehicle_id, data["trip_id"], json.dumps(trip_data, ensure_ascii=False)),
    )
    trip_climate_storage.write(db, vehicle_id, data["trip_id"], climate)


def _log(
    db: sqlite3.Connection, vehicle_id: int, kind: str, item_id: str,
    action: str, summary: str, before: list[dict], after: list[dict],
) -> int:
    cursor = db.execute(
        "INSERT INTO repair_log (vehicle_id, kind, item_id, action, summary, snapshot, "
        "result, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            vehicle_id, kind, item_id, action, summary,
            json.dumps(before, ensure_ascii=False),
            json.dumps(after, ensure_ascii=False),
            dt_util.utcnow().isoformat(),
        ),
    )
    return int(cursor.lastrowid)


def _moment(value: Any) -> float:
    """Comparable time; stored texts can have different UTC offsets."""
    parsed = dt_util.parse_datetime(str(value or ""))
    if parsed is None:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
    return parsed.timestamp()


def _ends_before_start(data: dict[str, Any]) -> bool:
    start, end = _moment(data.get("start_time")), _moment(data.get("end_time"))
    return bool(start and end and end < start)


def _day(value: Any) -> date | None:
    parsed = dt_util.parse_datetime(str(value or ""))
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.UTC)
    return dt_util.as_local(parsed).date()


def _broken_address(value: Any) -> bool:
    """Addresses written back as text (e.g. by hand-made SQL) instead of an object."""
    if value is None:
        return False
    if not isinstance(value, dict):
        return True
    return any('{"display' in str(value.get(key) or "") for key in ("display", "display_name"))


def _number(value: Any, name: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as err:
        raise RepairError("invalid_value", f"{name} must be a number") from err


def _clean_changes(changes: dict[str, Any], allowed: set[str]) -> dict[str, Any]:
    unknown = set(changes) - allowed
    if unknown:
        raise RepairError("invalid_field", f"Not changeable: {', '.join(sorted(unknown))}")
    clean: dict[str, Any] = {}
    for key, value in changes.items():
        if key.endswith(("_time",)):
            parsed = dt_util.parse_datetime(str(value or ""))
            if parsed is None:
                raise RepairError("invalid_value", f"{key} must be a date and time")
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
            # Trips and charges are stored in local time; statistics take the
            # calendar day and month from the text.
            clean[key] = dt_util.as_local(parsed).isoformat()
        elif key in {"notes", "currency", "start_address", "end_address"}:
            clean[key] = value
        elif key == "include_in_statistics":
            clean[key] = bool(value)
        else:
            clean[key] = _number(value, key)
    return clean


class TripRepairs:
    """Repairs for one vehicle (config entry)."""

    def __init__(self, hass, runtime: dict[str, Any]) -> None:
        self.hass = hass
        self.coordinator = runtime["coordinator"]
        self.storage = self.coordinator.storage
        self.database = self.storage.database
        self.vehicle_id = self.database.vehicle_id
        self.db_path = str(self.database.db_path)
        self.history = runtime.get("history")
        self.journey_rebuilder = runtime.get("journey_rebuilder")
        self.charge_manager = runtime.get("charge_manager")
        self.runtime = runtime

    # --- helpers ----------------------------------------------------------

    async def _run(self, function, *args):
        def _job():
            with sqlite3.connect(self.db_path) as db:
                ensure_table(db)
                result = function(db, *args)
                db.commit()
                return result
        return await self.hass.async_add_executor_job(_job)

    async def _address(self, latitude: Any, longitude: Any) -> Any:
        if latitude is None or longitude is None:
            return None
        try:
            return await self.coordinator._get_address({"latitude": latitude, "longitude": longitude})
        except Exception:
            _LOGGER.debug("Reverse geocoding failed during repair", exc_info=True)
            return None

    async def _refresh(self, days: set[date | None]) -> None:
        if self.history is not None:
            try:
                await self.history.refresh_statistics()
            except Exception:
                _LOGGER.exception("Statistics refresh failed after repair")
        if self.journey_rebuilder is not None:
            for day in sorted(day for day in days if day is not None):
                try:
                    await self.journey_rebuilder.async_rebuild_journeys(start_date=day, end_date=day)
                except Exception:
                    _LOGGER.exception("Journey rebuild failed after repair for %s", day)
        if hasattr(self.storage, "synchronize_last_charge"):
            await self.storage.synchronize_last_charge()
        # The sensors follow the selected vehicle and listen to this signal, not
        # to the coordinator. Drop their snapshot first, it may be seconds old.
        if self.history is not None and hasattr(self.history, "invalidate_sensor_data"):
            self.history.invalidate_sensor_data()
        self.coordinator.notify_vehicle_data_updated()

    def _recalculate_trip(self, data: dict[str, Any]) -> dict[str, Any]:
        trip = Trip.from_dict(dict(data))
        # Recalculate from scratch: derived values of the old state must not survive.
        for name in ("distance_km", "duration_seconds", "average_speed_kmh", "energy_used_kwh",
                     "consumption_kwh_100km", "soc_used", "soc_recovered", "regenerated_energy_kwh",
                     "elevation_change_m"):
            setattr(trip, name, None)
        trip._calculate_values()
        result = trip.to_dict()
        # Keep provenance: the trip was recorded by that version, only repaired now.
        for key in ("generator", "version"):
            if data.get(key) is not None:
                result[key] = data[key]
        for key, value in data.items():
            result.setdefault(key, value)
        return result

    # --- trips --------------------------------------------------------------

    async def async_update_trip(
        self, trip_id: str, changes: dict[str, Any], action: str = "update",
    ) -> dict[str, Any]:
        clean = _clean_changes(changes, TRIP_FIELDS)
        before = await self._run(snapshot_trip, self.vehicle_id, trip_id)
        if before is None:
            raise RepairError("not_found", "Trip not found")
        data = {**before["data"], **(before.get("climate") or {})}
        for endpoint in ("start", "end"):
            moved = any(f"{endpoint}_{key}" in clean for key in ("latitude", "longitude"))
            if moved:
                # A new position has a different terrain height and address.
                data[f"{endpoint}_elevation_m"] = None
                if f"{endpoint}_address" not in clean:
                    clean[f"{endpoint}_address"] = await self._address(
                        clean.get(f"{endpoint}_latitude", data.get(f"{endpoint}_latitude")),
                        clean.get(f"{endpoint}_longitude", data.get(f"{endpoint}_longitude")),
                    )
        data.update(clean)
        for endpoint in ("start", "end"):
            key = f"{endpoint}_address"
            if _broken_address(data.get(key)):
                data[key] = await self._address(data.get(f"{endpoint}_latitude"), data.get(f"{endpoint}_longitude"))
                clean.setdefault(key, data[key])
        if not clean:
            return {"log_id": None, "trip": before["data"]}
        if _ends_before_start(data):
            raise RepairError("invalid_value", "The end is before the start")
        data = self._recalculate_trip(data)
        summary = ", ".join(sorted(clean))

        def _apply(db):
            _write_trip(db, self.vehicle_id, data)
            after = snapshot_trip(db, self.vehicle_id, trip_id)
            return _log(db, self.vehicle_id, "trip", trip_id, action, summary, [before], [after])

        log_id = await self._run(_apply)
        await self._refresh({_day(before["data"].get("start_time")), _day(data.get("start_time"))})
        _LOGGER.info("Trip %s repaired (%s): %s", trip_id, action, summary)
        return {"log_id": log_id, "trip": data}

    async def async_copy_endpoint(self, trip_id: str, endpoint: str, source: str) -> dict[str, Any]:
        """Take the start from the previous trip's end, or the end from the next trip's start."""
        if (endpoint, source) not in {("start", "previous"), ("end", "next")}:
            raise RepairError("invalid_value", "Use start from previous or end from next")

        def _neighbour(db):
            row = db.execute(
                "SELECT json_extract(data, '$.start_time') FROM trips WHERE vehicle_id = ? AND trip_id = ?",
                (self.vehicle_id, trip_id),
            ).fetchone()
            if row is None:
                return None
            if source == "previous":
                sql = ("SELECT data FROM trips WHERE vehicle_id = ? AND json_extract(data, '$.start_time') < ? "
                       "ORDER BY json_extract(data, '$.start_time') DESC LIMIT 1")
            else:
                sql = ("SELECT data FROM trips WHERE vehicle_id = ? AND json_extract(data, '$.start_time') > ? "
                       "ORDER BY json_extract(data, '$.start_time') LIMIT 1")
            found = db.execute(sql, (self.vehicle_id, row[0])).fetchone()
            return json.loads(found[0]) if found else None

        neighbour = await self._run(_neighbour)
        if neighbour is None:
            raise RepairError("not_found", "No neighbouring trip")
        other = "end" if endpoint == "start" else "start"
        changes = {f"{endpoint}_{key}": neighbour.get(f"{other}_{key}") for key in ENDPOINT_KEYS}
        if _broken_address(changes[f"{endpoint}_address"]):
            # Leave it to update_trip to look the address up again.
            del changes[f"{endpoint}_address"]
        if changes[f"{endpoint}_latitude"] is None:
            raise RepairError("not_found", "The neighbouring trip has no position")
        result = await self.async_update_trip(trip_id, changes, action=f"copy_{endpoint}")
        return result

    async def async_rebuild_route(self, trip_id: str, entity_id: str | None = None) -> dict[str, Any]:
        """Rebuild the route from the recorder history and match it again."""
        before = await self._run(snapshot_trip, self.vehicle_id, trip_id)
        if before is None:
            raise RepairError("not_found", "Trip not found")
        try:
            built = await route_repair.async_build_route(self.hass, self.runtime, before["data"], entity_id)
        except route_repair.RouteRepairError as err:
            raise RepairError(err.code, str(err)) from err
        old_route = before.get("route") or {}
        route_storage = self.runtime["route_storage"]
        await route_storage.async_save_route(
            trip_id=trip_id, source_type="ha_recorder", points=built["points"],
            created_at=old_route.get("created_at") or dt_util.utcnow().isoformat(),
            matched_route=built["matched_route"], osrm_match_status=built["osrm_match_status"],
            osrm_match_reason=built["osrm_match_reason"], notify=False,
        )
        summary = f"{built['entity_id']}, {len(built['points'])} points, OSRM {built['osrm_match_status']}"

        def _apply(db):
            after = snapshot_trip(db, self.vehicle_id, trip_id)
            return _log(db, self.vehicle_id, "trip", trip_id, "route", summary, [before], [after])

        log_id = await self._run(_apply)
        await self._refresh({_day(before["data"].get("start_time"))})
        return {
            "log_id": log_id, "entity_id": built["entity_id"], "points": len(built["points"]),
            "osrm_match_status": built["osrm_match_status"], "osrm_match_reason": built["osrm_match_reason"],
            "candidates": built["candidates"],
        }

    # --- maintenance over a date range --------------------------------------

    def _trip_ids(self, db: sqlite3.Connection, start: date | None, end: date | None) -> list[str]:
        """Trips whose local start day lies in the range (both ends optional)."""
        rows = db.execute(
            "SELECT trip_id, json_extract(data, '$.start_time') FROM trips WHERE vehicle_id = ? "
            "ORDER BY json_extract(data, '$.start_time')",
            (self.vehicle_id,),
        ).fetchall()
        result = []
        for trip_id, start_time in rows:
            day = _day(start_time)
            if day is None or (start and day < start) or (end and day > end):
                continue
            result.append(trip_id)
        return result

    @staticmethod
    def _range_label(start: date | None, end: date | None) -> str:
        return f"{start.isoformat() if start else '…'} – {end.isoformat() if end else '…'}"

    async def async_recalculate_trips(
        self, start: date | None, end: date | None, capacity_kwh: float,
    ) -> dict[str, Any]:
        """Recalculate energy and consumption with another battery capacity."""
        if not capacity_kwh or capacity_kwh <= 0:
            raise RepairError("invalid_value", "The battery capacity must be greater than 0")

        def _read(db):
            return [snapshot_trip(db, self.vehicle_id, trip_id, with_route=False)
                    for trip_id in self._trip_ids(db, start, end)]

        before = [item for item in await self._run(_read) if item is not None]
        changed: list[dict] = []
        for item in before:
            data = {**item["data"], **(item.get("climate") or {})}
            if data.get("start_soc") is None or data.get("end_soc") is None:
                continue
            data["battery_capacity_kwh"] = float(capacity_kwh)
            changed.append(self._recalculate_trip(data))
        if not changed:
            return {"log_id": None, "trips": 0, "days": []}
        ids = {data["trip_id"] for data in changed}
        before = [item for item in before if item["id"] in ids]
        label = self._range_label(start, end)

        def _apply(db):
            for data in changed:
                _write_trip(db, self.vehicle_id, data)
            after = [snapshot_trip(db, self.vehicle_id, trip_id, with_route=False) for trip_id in ids]
            return _log(db, self.vehicle_id, "trip", label, "recalculate",
                        f"{len(changed)} trips, {capacity_kwh:g} kWh", before, after)

        log_id = await self._run(_apply)
        days = {_day(item["data"].get("start_time")) for item in before}
        await self._refresh(days)
        _LOGGER.info("Recalculated %s trips (%s) with %s kWh", len(changed), label, capacity_kwh)
        return {"log_id": log_id, "trips": len(changed), "days": sorted(day.isoformat() for day in days if day)}

    async def async_delete_trips(self, start: date | None, end: date | None) -> dict[str, Any]:
        """Delete all trips in a date range; the change log can restore them."""
        if start is None and end is None:
            raise RepairError("invalid_value", "Choose a start or end date")

        def _apply(db):
            ids = self._trip_ids(db, start, end)
            before = [snapshot_trip(db, self.vehicle_id, trip_id) for trip_id in ids]
            before = [item for item in before if item is not None]
            if not before:
                return None, []
            for item in before:
                _delete_trip_rows(db, self.vehicle_id, item["id"])
            after = [{"kind": "trip", "id": item["id"], "data": None, "climate": None, "route": None}
                     for item in before]
            log_id = _log(db, self.vehicle_id, "trip", self._range_label(start, end), "delete",
                          f"{len(before)} trips", before, after)
            return log_id, before

        log_id, before = await self._run(_apply)
        if not before:
            return {"log_id": None, "trips": 0, "days": []}
        days = {_day(item["data"].get("start_time")) for item in before}
        await self._refresh(days)
        _LOGGER.info("Deleted %s trips (%s) by maintenance", len(before), self._range_label(start, end))
        return {"log_id": log_id, "trips": len(before), "days": sorted(day.isoformat() for day in days if day)}

    def route_sources(self) -> list[str]:
        return route_repair.tracker_entities(self.runtime)

    async def async_delete_trip(self, trip_id: str) -> dict[str, Any]:
        before = await self._run(snapshot_trip, self.vehicle_id, trip_id)
        if before is None:
            raise RepairError("not_found", "Trip not found")

        def _apply(db):
            _delete_trip_rows(db, self.vehicle_id, trip_id)
            empty = {"kind": "trip", "id": trip_id, "data": None, "climate": None, "route": None}
            return _log(db, self.vehicle_id, "trip", trip_id, "delete", "deleted", [before], [empty])

        log_id = await self._run(_apply)
        await self._refresh({_day(before["data"].get("start_time"))})
        _LOGGER.info("Trip %s deleted by repair", trip_id)
        return {"log_id": log_id}

    # --- charges ------------------------------------------------------------

    async def _recalculate_charge(self, data: dict[str, Any], clean: dict[str, Any]) -> dict[str, Any]:
        charge = Charge.from_dict(dict(data))
        if "energy_added_kwh" in clean:
            charge.energy_source = "manual"
        if "end_soc" in clean:
            charge.end_soc_source = "manual"
        if "energy_billed_kwh" in clean:
            charge.energy_billed_source = "manual" if clean["energy_billed_kwh"] is not None else "none"
        # A new position can belong to another zone tariff.
        relocated = "start_latitude" in clean or "start_longitude" in clean
        if relocated or any(
            key in clean
            for key in ("cost_total", "energy_billed_kwh", "energy_added_kwh", "currency")
        ):
            charge.begin_manual_cost_edit()
            if "cost_total" in clean:
                for name in ("energy_cost", "session_fee", "time_fee", "blocking_fee", "parking_fee", "other_cost"):
                    setattr(charge, name, None)
                charge.cost_total = clean["cost_total"]
                charge.cost_source = "manual" if clean["cost_total"] is not None else "none"
            elif str(charge.cost_source or "") in {"home_tariff", "work_tariff", "none"} and self.charge_manager:
                self.charge_manager.cost_calculator.recalculate(charge)
            charge.finalize_costs()
        else:
            charge.recalculate_costs()
        return charge.to_dict()

    async def _relocate_charge(self, data: dict[str, Any], clean: dict[str, Any]) -> None:
        """New position: new address, charging site and user-site match."""
        latitude = clean.get("start_latitude", data.get("start_latitude"))
        longitude = clean.get("start_longitude", data.get("start_longitude"))
        data["end_latitude"], data["end_longitude"] = latitude, longitude
        if "start_address" not in clean:
            data["start_address"] = data["end_address"] = await self._address(latitude, longitude)
        for name in ("id", "name", "brand", "operator", "network", "quality", "distance_m", "type"):
            data[f"charging_site_{name}"] = None
        for name in ("power_kw", "capacity", "connectors"):
            data[f"charging_site_{name}"] = []
        site = None
        if hasattr(self.coordinator, "_get_charging_site"):
            site = await self.coordinator._get_charging_site({"latitude": latitude, "longitude": longitude})
        if site:
            data.update({
                "charging_site_id": site.get("site_id"),
                "charging_site_name": site.get("name"),
                "charging_site_brand": site.get("brand"),
                "charging_site_operator": site.get("operator"),
                "charging_site_network": site.get("network"),
                "charging_site_power_kw": list(site.get("power_kw") or []),
                "charging_site_capacity": list(site.get("capacity") or []),
                "charging_site_connectors": list(site.get("connectors") or []),
                "charging_site_quality": site.get("quality"),
                "charging_site_distance_m": site.get("distance_m"),
            })
        resolver = getattr(self.coordinator, "charging_location_resolver", None)
        if resolver is not None:
            charge = Charge.from_dict(dict(data))
            if await resolver.async_apply_user_location(charge):
                data.update({key: value for key, value in charge.to_dict().items() if key.startswith("charging_site_")})

    async def async_update_charge(self, charge_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        clean = _clean_changes(changes, CHARGE_FIELDS)
        before = await self._run(snapshot_charge, self.vehicle_id, charge_id)
        if before is None:
            raise RepairError("not_found", "Charge not found")
        data = dict(before["data"])
        data.update(clean)
        if "start_latitude" in clean or "start_longitude" in clean:
            await self._relocate_charge(data, clean)
        if _ends_before_start(data):
            raise RepairError("invalid_value", "The end is before the start")
        data = await self._recalculate_charge(data, clean)
        summary = ", ".join(sorted(clean))

        def _apply(db):
            db.execute(
                "INSERT OR REPLACE INTO charges (vehicle_id, charge_id, data) VALUES (?, ?, ?)",
                (self.vehicle_id, charge_id, json.dumps(data, ensure_ascii=False)),
            )
            after = snapshot_charge(db, self.vehicle_id, charge_id)
            return _log(db, self.vehicle_id, "charge", charge_id, "update", summary, [before], [after])

        log_id = await self._run(_apply)
        await self._refresh({_day(before["data"].get("start_time")), _day(data.get("start_time"))})
        _LOGGER.info("Charge %s repaired: %s", charge_id, summary)
        return {"log_id": log_id, "charge": data}

    async def async_delete_charge(self, charge_id: str) -> dict[str, Any]:
        before = await self._run(snapshot_charge, self.vehicle_id, charge_id)
        if before is None:
            raise RepairError("not_found", "Charge not found")

        def _apply(db):
            db.execute("DELETE FROM charges WHERE vehicle_id = ? AND charge_id = ?", (self.vehicle_id, charge_id))
            empty = {"kind": "charge", "id": charge_id, "data": None}
            return _log(db, self.vehicle_id, "charge", charge_id, "delete", "deleted", [before], [empty])

        log_id = await self._run(_apply)
        await self._refresh({_day(before["data"].get("start_time"))})
        _LOGGER.info("Charge %s deleted by repair", charge_id)
        return {"log_id": log_id}

    async def async_merge_charges(self, charge_id: str, other_id: str) -> dict[str, Any]:
        """Merge ``other_id`` into ``charge_id`` (e.g. a separate blocking-fee receipt).

        Times span both, SOC from the first start to the last end, energy and
        costs are added; the extra costs of the merged session go into
        ``other_cost`` so the cost breakdown stays readable.
        """
        if charge_id == other_id:
            raise RepairError("invalid_value", "A charge cannot be merged with itself")

        def _both(db):
            return (snapshot_charge(db, self.vehicle_id, charge_id),
                    snapshot_charge(db, self.vehicle_id, other_id))

        first, second = await self._run(_both)
        if first is None or second is None:
            raise RepairError("not_found", "Charge not found")
        main, extra = dict(first["data"]), second["data"]
        ordered = sorted((main, extra), key=lambda item: _moment(item.get("start_time")))
        main["start_time"] = ordered[0].get("start_time")
        main["start_soc"] = ordered[0].get("start_soc", main.get("start_soc"))
        latest = max((main, extra), key=lambda item: _moment(item.get("end_time")))
        main["end_time"] = latest.get("end_time")
        if latest.get("end_soc") is not None:
            main["end_soc"] = latest.get("end_soc")

        def _add(key):
            values = [item.get(key) for item in (first["data"], extra) if item.get(key) is not None]
            return round(sum(float(value) for value in values), 4) if values else None

        main["energy_added_kwh"] = _add("energy_added_kwh")
        main["energy_billed_kwh"] = _add("energy_billed_kwh")
        extra_cost = extra.get("cost_total")
        charge = Charge.from_dict(main)
        charge.begin_manual_cost_edit()
        if extra_cost is not None:
            charge.other_cost = round(float(charge.other_cost or 0) + float(extra_cost), 4)
            # A total without breakdown becomes the energy part, so the sum stays right.
            if charge.energy_cost is None and charge.cost_total is not None:
                charge.energy_cost = charge.cost_total
            charge.cost_source = charge.cost_source if charge.cost_source != "none" else "manual"
        charge.finalize_costs()
        merged = charge.to_dict()
        notes = [text for text in (first["data"].get("notes"), extra.get("notes")) if text]
        merged["notes"] = " / ".join(notes) or merged.get("notes")

        def _apply(db):
            db.execute(
                "INSERT OR REPLACE INTO charges (vehicle_id, charge_id, data) VALUES (?, ?, ?)",
                (self.vehicle_id, charge_id, json.dumps(merged, ensure_ascii=False)),
            )
            db.execute("DELETE FROM charges WHERE vehicle_id = ? AND charge_id = ?", (self.vehicle_id, other_id))
            after = [snapshot_charge(db, self.vehicle_id, charge_id), {"kind": "charge", "id": other_id, "data": None}]
            return _log(db, self.vehicle_id, "charge", charge_id, "merge", f"merged {other_id}",
                        [first, second], after)

        log_id = await self._run(_apply)
        await self._refresh({_day(first["data"].get("start_time")), _day(extra.get("start_time"))})
        _LOGGER.info("Charge %s merged into %s", other_id, charge_id)
        return {"log_id": log_id, "charge": merged}

    async def async_get(self, kind: str, item_id: str) -> dict[str, Any]:
        """Stored values of one trip or charge, for the repair form."""
        snapshot = snapshot_trip if kind == "trip" else snapshot_charge
        item = await self._run(snapshot, self.vehicle_id, item_id)
        if item is None:
            raise RepairError("not_found", f"{kind.capitalize()} not found")
        return {"kind": kind, "id": item_id, "data": {**item["data"], **(item.get("climate") or {})}}

    # --- log and undo -------------------------------------------------------

    async def async_log(self, limit: int = 50) -> list[dict[str, Any]]:
        def _read(db):
            rows = db.execute(
                "SELECT log_id, kind, item_id, action, summary, created_at, undone_at "
                "FROM repair_log WHERE vehicle_id = ? ORDER BY log_id DESC LIMIT ?",
                (self.vehicle_id, int(limit)),
            ).fetchall()
            names = ("log_id", "kind", "item_id", "action", "summary", "created_at", "undone_at")
            return [dict(zip(names, row)) for row in rows]
        return await self._run(_read)

    async def async_undo(self, log_id: int) -> dict[str, Any]:
        """Restore the state before a repair, if nothing changed since."""

        def _apply(db):
            row = db.execute(
                "SELECT snapshot, result, undone_at FROM repair_log WHERE vehicle_id = ? AND log_id = ?",
                (self.vehicle_id, int(log_id)),
            ).fetchone()
            if row is None:
                raise RepairError("not_found", "Repair not found")
            if row[2]:
                raise RepairError("already_undone", "This repair was already undone")
            before, after = json.loads(row[0]), json.loads(row[1] or "[]")
            for item in after:
                if item["kind"] == "trip":
                    current = snapshot_trip(db, self.vehicle_id, item["id"], with_route="route" in item)
                else:
                    current = snapshot_charge(db, self.vehicle_id, item["id"])
                if (current or {}).get("data") != item.get("data"):
                    raise RepairError("changed_since", f"{item['id']} was changed after this repair")
            for item in before:
                _restore(db, self.vehicle_id, item)
            db.execute(
                "UPDATE repair_log SET undone_at = ? WHERE log_id = ?",
                (dt_util.utcnow().isoformat(), int(log_id)),
            )
            return before

        before = await self._run(_apply)
        await self._refresh({_day((item.get("data") or {}).get("start_time")) for item in before})
        _LOGGER.info("Repair %s undone", log_id)
        return {"log_id": int(log_id), "restored": [item["id"] for item in before]}
