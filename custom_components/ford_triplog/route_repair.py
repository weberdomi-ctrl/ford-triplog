"""Rebuild a trip's route from the Home Assistant recorder history.

When the live route is missing or wrong (phone without a fix, stale
vehicle position), the phone positions are usually still in the recorder
(10 days by default). They are read through the recorder history API, the
trace is chosen like at the end of a live trip, and OSRM matches it again.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import ROUTE_SOURCE_HA_DEVICE_TRACKER
from .osrm_client import FordTriplogOSRMClient, FordTriplogOSRMError
from .osrm_policy import skip_osrm_for_short_trip
from .route_matching import RouteMatchRejected, verified_osrm_match
from .route_quality import normalize_tracker_attributes
from .route_tracker import FordTriplogRouteTracker

_LOGGER = logging.getLogger(__name__)

# Positions without a fix (0 m) or coarser than this say nothing about a route.
MAX_ACCURACY_M = 200.0
# The phone often reports a little before or after the vehicle.
WINDOW_MARGIN = timedelta(minutes=2)


class RouteRepairError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _parse(value: Any) -> datetime | None:
    parsed = dt_util.parse_datetime(str(value or ""))
    if parsed is None:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt_util.get_default_time_zone())


async def async_history_states(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime,
) -> list[Any]:
    """States of one entity from the recorder (with attributes)."""
    if "recorder" not in hass.config.components:
        raise RouteRepairError("no_recorder", "The recorder is not running")
    from homeassistant.components.recorder import get_instance, history

    result = await get_instance(hass).async_add_executor_job(
        partial(
            history.state_changes_during_period, hass, start, end, entity_id,
            no_attributes=False, include_start_time_state=False,
        )
    )
    return list(result.get(entity_id, []))


def points_from_states(states: list[Any]) -> list[dict[str, Any]]:
    """Route points like the live tracker stores them; unusable fixes dropped."""
    points: list[dict[str, Any]] = []
    last: tuple[float, float] | None = None
    for state in states:
        attributes = getattr(state, "attributes", {}) or {}
        try:
            latitude = float(attributes["latitude"])
            longitude = float(attributes["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        extras = normalize_tracker_attributes(attributes)
        accuracy = extras.get("gps_accuracy")
        if accuracy is not None and (accuracy <= 0 or accuracy > MAX_ACCURACY_M):
            continue
        if (latitude, longitude) == last:
            continue
        last = (latitude, longitude)
        points.append({
            "timestamp": state.last_updated.isoformat(),
            "latitude": latitude, "longitude": longitude, **extras,
        })
    return points


def tracker_entities(runtime: dict[str, Any]) -> list[str]:
    tracker = runtime.get("route_tracker")
    if tracker is None or getattr(tracker, "source_type", None) != ROUTE_SOURCE_HA_DEVICE_TRACKER:
        return []
    return [entity for entity in tracker._source_entities() if entity.startswith("device_tracker.")]


async def async_build_route(
    hass: HomeAssistant, runtime: dict[str, Any], trip: dict[str, Any], entity_id: str | None = None,
) -> dict[str, Any]:
    """Points, chosen entity and OSRM result for one trip; nothing is saved."""
    start, end = _parse(trip.get("start_time")), _parse(trip.get("end_time"))
    if start is None or end is None:
        raise RouteRepairError("invalid_value", "The trip has no start or end time")
    entities = [entity_id] if entity_id else tracker_entities(runtime)
    if not entities:
        raise RouteRepairError("no_tracker", "No phone tracker is configured for routes")

    candidates: dict[str, list[dict[str, Any]]] = {}
    for entity in entities:
        states = await async_history_states(hass, entity, start - WINDOW_MARGIN, end + WINDOW_MARGIN)
        candidates[entity] = points_from_states(states)

    start_point = {"timestamp": start.isoformat(),
                   "latitude": trip.get("start_latitude"), "longitude": trip.get("start_longitude")}
    end_point = {"timestamp": end.isoformat(),
                 "latitude": trip.get("end_latitude"), "longitude": trip.get("end_longitude")}
    has_positions = all(point["latitude"] is not None and point["longitude"] is not None
                        for point in (start_point, end_point))

    selected_entity, selected = None, []
    if entity_id:
        # The user picked the phone: take its trace within the margin.
        selected_entity, selected = entity_id, candidates.get(entity_id, [])
    elif has_positions:
        window_start = dict(start_point, timestamp=(start - WINDOW_MARGIN).isoformat())
        window_end = dict(end_point, timestamp=(end + WINDOW_MARGIN).isoformat())
        selected_entity, selected = FordTriplogRouteTracker._select_tracker_candidate(
            candidates, window_start, window_end, entities, trip.get("distance_km"),
        )
    if len(selected) < 2:
        counts = ", ".join(f"{entity}: {len(points)}" for entity, points in candidates.items())
        raise RouteRepairError("no_trace", f"No usable phone trace for this trip ({counts})")

    points = selected
    if has_positions:
        points, _correction = FordTriplogRouteTracker._route_points_for_trace(start_point, end_point, selected)

    tracker = runtime.get("route_tracker")
    matched_route, status, reason = None, "not_attempted", None
    if (
        tracker is not None and tracker.osrm_enabled and tracker.osrm_url
        and not skip_osrm_for_short_trip(trip.get("distance_km"), tracker.osrm_min_trip_distance_km)
    ):
        client = FordTriplogOSRMClient(hass, tracker.osrm_url, radius_meters=tracker.osrm_match_radius)
        try:
            matched_route = await verified_osrm_match(
                client, points, url=tracker.osrm_url, radius=tracker.osrm_match_radius,
            )
            status = matched_route.get("coverage_status", "complete")
            reason = matched_route.get("coverage_reason")
        except RouteMatchRejected as err:
            reason = str(err)
            status = "incomplete" if reason.startswith("incomplete_") or reason in {
                "no_usable_gps_segment", "too_many_gps_gaps"} else "rejected"
        except FordTriplogOSRMError as err:
            status, reason = "error", str(err)
    _LOGGER.info(
        "Route rebuilt from recorder for trip %s: %s, %s points, OSRM %s",
        trip.get("trip_id"), selected_entity, len(points), status,
    )
    return {
        "entity_id": selected_entity, "points": points, "matched_route": matched_route,
        "osrm_match_status": status, "osrm_match_reason": reason,
        "candidates": {entity: len(found) for entity, found in candidates.items()},
    }
