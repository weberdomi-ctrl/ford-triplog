"""Fill in outside temperature and elevation for trips recorded before 2.9.

Live trips get their temperature and elevation at start and end (see
``trip_climate.py``). Older trips have none, so the statistics by
temperature would only cover the last few days. This backfill looks the
values up once, from Open-Meteo:

- temperature: hourly 2 m air temperature from the historical weather
  archive (ERA5 reanalysis), interpolated to the start and end time; the
  archive lags a few days behind, newer trips are left out
- elevation: terrain height (Copernicus DEM) at start and end

Requests are grouped: one archive request per rounded location (about 1 km,
like the live lookup) for the whole date range of its trips, elevations in
batches of up to 100 points. Values already stored are never overwritten.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from typing import Any

from . import trip_climate_storage

_LOGGER = logging.getLogger(__name__)

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
ELEVATION_URL = "https://api.open-meteo.com/v1/elevation"
REQUEST_TIMEOUT_SECONDS = 20
# ERA5 data lags about five days; trips newer than this are skipped.
ARCHIVE_DELAY_DAYS = 6
ELEVATION_BATCH = 100
# Pause between requests, to stay well below Open-Meteo's fair-use limits.
REQUEST_PAUSE_SECONDS = 0.3
SOURCE = "open_meteo_archive"


@dataclass
class BackfillResult:
    trips_checked: int = 0
    temperature_updated: int = 0
    elevation_updated: int = 0
    skipped_recent: int = 0
    requests: int = 0
    failed_requests: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trips_checked": self.trips_checked,
            "temperature_updated": self.temperature_updated,
            "elevation_updated": self.elevation_updated,
            "skipped_recent": self.skipped_recent,
            "requests": self.requests,
            "failed_requests": self.failed_requests,
        }


def _coordinate(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _point(latitude: Any, longitude: Any) -> tuple[float, float] | None:
    lat, lon = _coordinate(latitude), _coordinate(longitude)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    if lat == 0 and lon == 0:
        return None
    return lat, lon


def _utc(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def read_candidates(
    db: sqlite3.Connection,
    vehicle_id: int,
    start: date | None = None,
    end: date | None = None,
) -> list[dict[str, Any]]:
    """Trips of a vehicle with their positions, times and climate values."""

    where = "vehicle_id = ?"
    params: list[Any] = [int(vehicle_id)]
    if start:
        where += " AND day >= ?"
        params.append(start.isoformat())
    if end:
        where += " AND day <= ?"
        params.append(end.isoformat())
    cursor = db.execute(
        f"""
        SELECT trip_id, start_time, end_time, start_latitude, start_longitude,
            end_latitude, end_longitude, start_outside_temp_c, end_outside_temp_c,
            avg_outside_temp_c, start_elevation_m, end_elevation_m
        FROM v_trips WHERE {where} ORDER BY start_time
        """,
        params,
    )
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def plan_temperature(
    trips: list[dict[str, Any]], today: date,
) -> tuple[dict[tuple[str, str], list[tuple[str, str, datetime]]], int]:
    """Group the start/end points that need a temperature by rounded location.

    Returns ``{(lat, lon): [(trip_id, "start"|"end", utc_time), ...]}`` and the
    number of trips left out because the archive has no data for them yet.
    """

    groups: dict[tuple[str, str], list[tuple[str, str, datetime]]] = {}
    recent = 0
    newest = today - timedelta(days=ARCHIVE_DELAY_DAYS)
    for trip in trips:
        if trip.get("start_outside_temp_c") is not None or trip.get("avg_outside_temp_c") is not None:
            continue
        start_time = _utc(trip.get("start_time"))
        if start_time is None:
            continue
        if start_time.date() > newest:
            recent += 1
            continue
        for endpoint, time_key in (("start", "start_time"), ("end", "end_time")):
            point = _point(trip.get(f"{endpoint}_latitude"), trip.get(f"{endpoint}_longitude"))
            when = _utc(trip.get(time_key)) or start_time
            if point is None:
                continue
            key = (f"{point[0]:.2f}", f"{point[1]:.2f}")
            groups.setdefault(key, []).append((trip["trip_id"], endpoint, when))
    return groups, recent


def interpolate(times: list[str], values: list[Any], when: datetime) -> float | None:
    """Temperature at ``when`` from hourly UTC values (linear between hours)."""

    if not times:
        return None
    base = datetime.fromisoformat(times[0]).replace(tzinfo=timezone.utc)
    offset = (when - base).total_seconds() / 3600
    index = int(offset // 1)
    if index < 0 or index >= len(values):
        return None
    first = values[index]
    second = values[index + 1] if index + 1 < len(values) else None
    if first is None:
        return None
    if second is None:
        return round(float(first), 1)
    fraction = offset - index
    return round(float(first) + (float(second) - float(first)) * fraction, 1)


async def _get_json(session: Any, url: str, params: dict[str, str]) -> Any:
    async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
        async with session.get(url, params=params) as response:
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            return await response.json(content_type=None)


async def fetch_temperatures(
    session: Any,
    groups: dict[tuple[str, str], list[tuple[str, str, datetime]]],
    result: BackfillResult,
) -> dict[str, dict[str, float]]:
    """``{trip_id: {"start": °C, "end": °C}}`` from the weather archive."""

    values: dict[str, dict[str, float]] = {}
    for (latitude, longitude), points in groups.items():
        first = min(when for _trip, _endpoint, when in points).date()
        last = (max(when for _trip, _endpoint, when in points) + timedelta(hours=1)).date()
        params = {
            "latitude": latitude,
            "longitude": longitude,
            "start_date": first.isoformat(),
            "end_date": last.isoformat(),
            "hourly": "temperature_2m",
            "timezone": "GMT",
            "temperature_unit": "celsius",
        }
        result.requests += 1
        try:
            payload = await _get_json(session, ARCHIVE_URL, params)
            hourly = payload.get("hourly") or {}
            times = hourly.get("time") or []
            series = hourly.get("temperature_2m") or []
        except Exception as err:  # noqa: BLE001 - one location failing is fine
            result.failed_requests += 1
            _LOGGER.debug("Open-Meteo archive failed for %s,%s: %s", latitude, longitude, err)
            continue
        for trip_id, endpoint, when in points:
            temperature = interpolate(times, series, when)
            if temperature is not None and -60 <= temperature <= 60:
                values.setdefault(trip_id, {})[endpoint] = temperature
        if REQUEST_PAUSE_SECONDS:
            await asyncio.sleep(REQUEST_PAUSE_SECONDS)
    return values


def plan_elevation(trips: list[dict[str, Any]]) -> list[tuple[str, str, str, str]]:
    """``(trip_id, endpoint, lat, lon)`` for points without an elevation."""

    points = []
    for trip in trips:
        for endpoint in ("start", "end"):
            if trip.get(f"{endpoint}_elevation_m") is not None:
                continue
            point = _point(trip.get(f"{endpoint}_latitude"), trip.get(f"{endpoint}_longitude"))
            if point is None:
                continue
            points.append((trip["trip_id"], endpoint, f"{point[0]:.3f}", f"{point[1]:.3f}"))
    return points


async def fetch_elevations(
    session: Any,
    points: list[tuple[str, str, str, str]],
    result: BackfillResult,
) -> dict[str, dict[str, float]]:
    """``{trip_id: {"start": m, "end": m}}`` from the elevation API."""

    values: dict[str, dict[str, float]] = {}
    unique = sorted({(lat, lon) for _trip, _endpoint, lat, lon in points})
    heights: dict[tuple[str, str], float] = {}
    for offset in range(0, len(unique), ELEVATION_BATCH):
        batch = unique[offset:offset + ELEVATION_BATCH]
        params = {
            "latitude": ",".join(lat for lat, _lon in batch),
            "longitude": ",".join(lon for _lat, lon in batch),
        }
        result.requests += 1
        try:
            payload = await _get_json(session, ELEVATION_URL, params)
            elevations = payload.get("elevation") or []
        except Exception as err:  # noqa: BLE001 - one batch failing is fine
            result.failed_requests += 1
            _LOGGER.debug("Open-Meteo elevation batch failed: %s", err)
            continue
        for point, height in zip(batch, elevations):
            try:
                height = float(height)
            except (TypeError, ValueError):
                continue
            if isfinite(height) and -500 <= height <= 9000:
                heights[point] = round(height)
        if REQUEST_PAUSE_SECONDS:
            await asyncio.sleep(REQUEST_PAUSE_SECONDS)
    for trip_id, endpoint, lat, lon in points:
        if (lat, lon) in heights:
            values.setdefault(trip_id, {})[endpoint] = heights[(lat, lon)]
    return values


def merge(
    db: sqlite3.Connection,
    vehicle_id: int,
    temperatures: dict[str, dict[str, float]],
    elevations: dict[str, dict[str, float]],
    result: BackfillResult,
) -> None:
    """Add the looked-up values to ``trip_climate`` without overwriting any."""

    trip_ids = sorted(set(temperatures) | set(elevations))
    existing = trip_climate_storage.load(db, vehicle_id, trip_ids)
    for trip_id in trip_ids:
        row = dict(existing.get(trip_id) or {})
        changed_temperature = changed_elevation = False
        found = temperatures.get(trip_id) or {}
        if found and row.get("start_outside_temp_c") is None and row.get("avg_outside_temp_c") is None:
            start = found.get("start")
            end = found.get("end")
            row["start_outside_temp_c"] = start
            row["end_outside_temp_c"] = end
            known = [value for value in (start, end) if value is not None]
            row["avg_outside_temp_c"] = round(sum(known) / len(known), 1) if known else None
            row["outside_temp_change_c"] = (
                round(end - start, 1) if start is not None and end is not None else None
            )
            row["outside_temp_source"] = SOURCE if start is not None else row.get("outside_temp_source")
            row["end_outside_temp_source"] = SOURCE if end is not None else row.get("end_outside_temp_source")
            changed_temperature = bool(known)
        heights = elevations.get(trip_id) or {}
        for endpoint in ("start", "end"):
            key = f"{endpoint}_elevation_m"
            if row.get(key) is None and heights.get(endpoint) is not None:
                row[key] = heights[endpoint]
                changed_elevation = True
        if changed_elevation and row.get("start_elevation_m") is not None and row.get("end_elevation_m") is not None:
            row["elevation_change_m"] = round(row["end_elevation_m"] - row["start_elevation_m"])
        if changed_temperature or changed_elevation:
            trip_climate_storage.write(db, vehicle_id, trip_id, row)
            result.temperature_updated += int(changed_temperature)
            result.elevation_updated += int(changed_elevation)
    db.commit()


async def async_backfill(
    hass: Any,
    session: Any,
    db_path: str,
    vehicle_id: int,
    *,
    start: date | None = None,
    end: date | None = None,
    temperature: bool = True,
    elevation: bool = True,
    today: date | None = None,
) -> BackfillResult:
    """Look up missing temperatures and elevations for one vehicle's trips."""

    result = BackfillResult()

    def _read() -> list[dict[str, Any]]:
        with sqlite3.connect(db_path) as db:
            return read_candidates(db, vehicle_id, start, end)

    trips = await hass.async_add_executor_job(_read)
    result.trips_checked = len(trips)
    temperatures: dict[str, dict[str, float]] = {}
    elevations: dict[str, dict[str, float]] = {}
    if temperature:
        groups, result.skipped_recent = plan_temperature(trips, today or datetime.now(timezone.utc).date())
        temperatures = await fetch_temperatures(session, groups, result)
    if elevation:
        elevations = await fetch_elevations(session, plan_elevation(trips), result)

    def _write() -> None:
        with sqlite3.connect(db_path) as db:
            merge(db, vehicle_id, temperatures, elevations, result)

    await hass.async_add_executor_job(_write)
    return result
