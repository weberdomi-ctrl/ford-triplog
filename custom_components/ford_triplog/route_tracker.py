"""
Ford Triplog

Route Tracker

Version: 2.3.0
Build: 23029 - 60 second active-route persistence

Changes:
- Captures every accepted GPS point immediately in memory.
- Persists active route snapshots to SQLite at most once per minute.
- Persists start, pause/resume, shutdown and final route state immediately.
- Restores active or paused route points after HA/integration reload.
- Raw route points remain independent from Trip/Journey storage.
"""

from __future__ import annotations

import asyncio
import logging
from math import isfinite
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from homeassistant.core import Event, HomeAssistant, State
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ROUTE_GEOCODED_ENTITY,
    CONF_ROUTE_DEVICE_TRACKER_ENTITY,
    CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY,
    CONF_ROUTE_LATITUDE_ENTITY,
    CONF_ROUTE_LONGITUDE_ENTITY,
    CONF_ROUTE_SOURCE_TYPE,
    CONF_ROUTE_TRACKER_ENABLED,
    CONF_OSRM_ENABLED,
    CONF_OSRM_URL,
    CONF_OSRM_MATCH_RADIUS,
    CONF_OSRM_MIN_TRIP_DISTANCE_KM,
    DEFAULT_OSRM_ENABLED,
    DEFAULT_OSRM_URL,
    DEFAULT_OSRM_MATCH_RADIUS,
    DEFAULT_OSRM_MIN_TRIP_DISTANCE_KM,
    ROUTE_SOURCE_ABRP,
    ROUTE_SOURCE_HA_GEOCODED,
    ROUTE_SOURCE_HA_DEVICE_TRACKER,
)
from .route_storage import FordTriplogRouteStorage
from .osrm_client import (
    FordTriplogOSRMClient,
    FordTriplogOSRMError,
)
from .route_quality import distance_m, normalize_tracker_attributes, geometry_coordinates
from .route_matching import verified_osrm_match, RouteMatchRejected
from .osrm_policy import skip_osrm_for_short_trip

_LOGGER = logging.getLogger(__name__)

ABRP_DEBOUNCE_SECONDS = 0.75
ABRP_MAX_PAIR_DELTA_SECONDS = 2.0
ROUTE_PERSIST_INTERVAL_SECONDS = 60.0
ROUTE_SOURCE_VEHICLE_FALLBACK = "vehicle_gps_fallback"
# The trip start is corrected from a phone trace only if the phone had a fix
# within this time after the start.
TRACE_START_MAX_DELAY_SECONDS = 120


class FordTriplogRouteTracker:
    """Record normalized GPS points for the current Trip ID."""

    def __init__(
        self,
        hass: HomeAssistant,
        storage: FordTriplogRouteStorage,
        config: dict[str, Any],
        *,
        start_point_correction_callback: Callable[
            [str, dict[str, Any]], Awaitable[bool | str | None]
        ] | None = None,
    ) -> None:
        self.hass = hass
        self.storage = storage
        self.config = config
        self.start_point_correction_callback = (
            start_point_correction_callback
        )

        self.enabled = bool(
            config.get(CONF_ROUTE_TRACKER_ENABLED, False)
        )
        self.source_type = str(
            config.get(
                CONF_ROUTE_SOURCE_TYPE,
                ROUTE_SOURCE_ABRP,
            )
            or ROUTE_SOURCE_ABRP
        )
        self.route_source_type = self.source_type

        self.latitude_entity = config.get(
            CONF_ROUTE_LATITUDE_ENTITY
        )
        self.longitude_entity = config.get(
            CONF_ROUTE_LONGITUDE_ENTITY
        )
        self.geocoded_entity = config.get(
            CONF_ROUTE_GEOCODED_ENTITY
        )
        self.device_tracker_entity = config.get(
            CONF_ROUTE_DEVICE_TRACKER_ENTITY
        )

        self.secondary_tracker_entity = config.get(CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY)
        self._tracker_candidates: dict[str, list[dict[str, Any]]] = {}
        self.trace_start_correction: dict[str, Any] | None = None

        self.osrm_enabled = bool(
            config.get(CONF_OSRM_ENABLED, DEFAULT_OSRM_ENABLED)
        )
        self.osrm_url = str(
            config.get(CONF_OSRM_URL, DEFAULT_OSRM_URL) or ""
        ).strip().rstrip("/")
        self.osrm_match_radius = float(
            config.get(
                CONF_OSRM_MATCH_RADIUS,
                DEFAULT_OSRM_MATCH_RADIUS,
            )
        )
        self.osrm_min_trip_distance_km = float(
            config.get(
                CONF_OSRM_MIN_TRIP_DISTANCE_KM,
                DEFAULT_OSRM_MIN_TRIP_DISTANCE_KM,
            )
        )

        self.active_trip_id: str | None = None
        self.paused_trip_id: str | None = None
        self.points: list[dict[str, Any]] = []

        self._remove_listener = None
        self._last_coordinate: tuple[float, float] | None = None
        self._debounce_task: asyncio.Task | None = None
        self._persist_lock = asyncio.Lock()
        self._last_persist_monotonic: float | None = None
        self._route_created_at: str | None = None
        self._provisional_start_trip_id: str | None = None
        self._source_rejected_trip_id: str | None = None

    async def async_setup(self) -> None:
        """Set up route storage and source listeners."""

        await self.storage.async_setup()

        if not self.enabled:
            _LOGGER.info("Route Tracker disabled")
            return

        entities = self._source_entities()
        if not entities:
            _LOGGER.warning(
                "Route Tracker enabled but no source entities are configured"
            )
            return

        self._remove_listener = async_track_state_change_event(
            self.hass,
            entities,
            self._source_changed,
        )

        _LOGGER.info(
            "Route Tracker ready: source=%s entities=%s",
            self.source_type,
            ", ".join(entities),
        )

    async def async_shutdown(self) -> None:
        """Persist current state and remove Route Tracker listeners."""

        if self.active_trip_id is not None:
            await self._persist_current_route("active")
        elif self.paused_trip_id is not None:
            await self._persist_current_route("paused")

        self._cancel_debounce()

        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None

    def _uses_two_trackers(self) -> bool:
        return (
            self.source_type == ROUTE_SOURCE_HA_DEVICE_TRACKER
            and bool(self.secondary_tracker_entity)
            and self.secondary_tracker_entity != self.device_tracker_entity
        )

    def paired_phone_entities(self) -> list[str]:
        """Both route phones when a primary and a secondary are configured."""
        return self._source_entities() if self._uses_two_trackers() else []

    def _source_entities(self) -> list[str]:
        """Return configured source entities."""

        if self.source_type == ROUTE_SOURCE_HA_GEOCODED:
            return [
                entity_id
                for entity_id in (self.geocoded_entity,)
                if entity_id
            ]

        if self.source_type == ROUTE_SOURCE_HA_DEVICE_TRACKER:
            return [
                entity_id
                for entity_id in dict.fromkeys((self.device_tracker_entity, self.secondary_tracker_entity))
                if entity_id
            ]

        return [
            entity_id
            for entity_id in (
                self.latitude_entity,
                self.longitude_entity,
            )
            if entity_id
        ]

    async def async_recover(
        self,
        trip_id: str,
        *,
        paused: bool,
        start_latitude: Any = None,
        start_longitude: Any = None,
        start_timestamp: Any = None,
    ) -> None:
        """Restore one active/paused route after integration reload."""

        if not self.enabled:
            return

        trip_id = str(trip_id)
        stored = await self.storage.async_load_route(trip_id)

        if isinstance(stored, dict):
            stored_status = str(
                stored.get("status") or "completed"
            )

            if stored_status in ("active", "paused"):
                self._tracker_candidates = (
                    stored.get("tracker_candidates") or {}
                    if self._uses_two_trackers() else {}
                )
                raw_points = stored.get("points", [])
                self.points = [
                    dict(point)
                    for point in raw_points
                    if isinstance(point, dict)
                ]

                stored_source = str(
                    stored.get("source_type")
                    or self.source_type
                )
                if stored_source == ROUTE_SOURCE_VEHICLE_FALLBACK:
                    self.route_source_type = stored_source
                    self._source_rejected_trip_id = trip_id
                else:
                    self.route_source_type = (
                        stored_source
                        if stored_source == self.source_type
                        else "mixed"
                    )
                    self._source_rejected_trip_id = None
                self._route_created_at = (
                    stored.get("created_at")
                    or dt_util.now().isoformat()
                )

                self._last_coordinate = (
                    self._coordinate_from_point(
                        self.points[-1]
                    )
                    if self.points
                    else None
                )
                self._provisional_start_trip_id = None

                if paused:
                    self.paused_trip_id = trip_id
                    self.active_trip_id = None
                    status = "paused"
                else:
                    self.active_trip_id = trip_id
                    self.paused_trip_id = None
                    status = "active"

                await self._persist_current_route(status)

                _LOGGER.info(
                    "Route Tracker recovered %s route for trip %s "
                    "with %s GPS points",
                    status,
                    trip_id,
                    len(self.points),
                )
                return

        # No recoverable route exists yet. Create one from the authoritative
        # Trip start GPS so a reload can no longer lose the entire route.
        self.active_trip_id = None if paused else trip_id
        self.paused_trip_id = trip_id if paused else None
        self.points = []
        self._tracker_candidates = {}
        self._last_coordinate = None
        self.route_source_type = self.source_type
        self._route_created_at = dt_util.now().isoformat()
        self._provisional_start_trip_id = None
        self._source_rejected_trip_id = None

        self._append_external_point(
            start_latitude,
            start_longitude,
            start_timestamp,
        )

        await self._persist_current_route(
            "paused" if paused else "active"
        )

        _LOGGER.info(
            "Route Tracker recovery created %s route for trip %s "
            "with %s GPS points",
            "paused" if paused else "active",
            trip_id,
            len(self.points),
        )

    async def async_start(
        self,
        trip_id: str,
        *,
        start_latitude: Any = None,
        start_longitude: Any = None,
        start_timestamp: Any = None,
        provisional_start: bool = False,
    ) -> None:
        """Start or resume recording points for one Trip ID."""

        if not self.enabled:
            return

        trip_id = str(trip_id)

        if self.paused_trip_id == trip_id:
            self.paused_trip_id = None
            self.active_trip_id = trip_id
            await self._persist_current_route("active")

            _LOGGER.info(
                "Route Tracker resumed for trip %s with %s GPS points",
                trip_id,
                len(self.points),
            )
            return

        if self.active_trip_id is not None:
            if self.active_trip_id == trip_id:
                return
            await self.async_finalize()

        # Also recover automatically if the route file already exists.
        stored = await self.storage.async_load_route(trip_id)
        if (
            isinstance(stored, dict)
            and stored.get("status") in ("active", "paused")
        ):
            await self.async_recover(
                trip_id,
                paused=False,
                start_latitude=start_latitude,
                start_longitude=start_longitude,
                start_timestamp=start_timestamp,
            )
            return

        self._cancel_debounce()

        self.active_trip_id = trip_id
        self.paused_trip_id = None
        self.points = []
        self._tracker_candidates = {}
        self._last_coordinate = None
        self.route_source_type = self.source_type
        self._route_created_at = dt_util.now().isoformat()
        self._source_rejected_trip_id = None

        start_point_added = self._append_external_point(
            start_latitude,
            start_longitude,
            start_timestamp,
        )
        self._provisional_start_trip_id = (
            trip_id
            if provisional_start and start_point_added
            else None
        )

        # Fix 06: create the recovery file immediately.
        await self._persist_current_route("active")

        _LOGGER.info(
            "Route Tracker started for trip %s",
            trip_id,
        )

    async def async_pause(self) -> None:
        """Pause capture for Smart Trip without discarding points."""

        if self.active_trip_id is None:
            return

        self._cancel_debounce()
        self.paused_trip_id = self.active_trip_id
        self.active_trip_id = None

        await self._persist_current_route("paused")

        _LOGGER.info(
            "Route Tracker paused for Smart Trip %s with %s GPS points",
            self.paused_trip_id,
            len(self.points),
        )

    def reject_current_source(
        self,
        *,
        reason: str,
        start_latitude: Any = None,
        start_longitude: Any = None,
        start_timestamp: Any = None,
    ) -> bool:
        """Ignore the configured auxiliary GPS source for the current Trip.

        Keep only the authoritative vehicle start point. The final authoritative
        vehicle end point is appended by ``async_finalize``.
        """

        trip_id = self.active_trip_id or self.paused_trip_id
        if trip_id is None:
            return False

        self._source_rejected_trip_id = trip_id
        self._provisional_start_trip_id = None
        self.route_source_type = ROUTE_SOURCE_VEHICLE_FALLBACK

        trusted_start_supplied = (
            start_latitude is not None and start_longitude is not None
        )
        if trusted_start_supplied:
            self.points = []
            self._last_coordinate = None
            self._append_external_point(
                start_latitude,
                start_longitude,
                start_timestamp,
            )
        elif self.points:
            self.points = [dict(self.points[0])]
            self._last_coordinate = self._coordinate_from_point(self.points[0])
        else:
            self._last_coordinate = None

        _LOGGER.warning(
            "Route Tracker source rejected for trip %s: %s; "
            "keeping vehicle GPS endpoints only",
            trip_id,
            reason,
        )
        return True

    @staticmethod
    def _point_time(point):
        timestamp = datetime.fromisoformat(point["timestamp"])
        return (timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)).timestamp()

    @staticmethod
    def _route_points_for_trace(start_point, end_point, selected):
        """Route points and an optional start correction for a chosen trace.

        Vehicle positions that do not match the trace are stale and left
        out; the trace start then replaces the trip start. A phone that got
        its first fix only minutes after the start (live 17.12.2026: 2 km
        later) says nothing about the start, so the vehicle start is kept.
        """
        start_matches = distance_m(start_point, selected[0]) <= 250
        end_matches = distance_m(end_point, selected[-1]) <= 250
        trace_late = (
            FordTriplogRouteTracker._point_time(selected[0])
            - FordTriplogRouteTracker._point_time(start_point)
            > TRACE_START_MAX_DELAY_SECONDS
        )
        keep_start = start_matches or trace_late
        points = (
            ([start_point] if keep_start else [])
            + list(selected)
            + ([end_point] if end_matches else [])
        )
        return points, (None if keep_start else dict(selected[0]))

    @staticmethod
    def _select_tracker_candidate(
        candidates, start, end, priorities, trip_distance_km=None,
    ):
        """Select the phone trace that belongs to this trip.

        1. Normal case: the first moving trace that starts within 250 m of
           the vehicle start and ends within 250 m of the vehicle end.
        2. FordPass sometimes reports stale positions (live 16.12.2026: the
           charger position from 40 min before, at ignition OFF at home, and
           no update for hours). If the odometer moved at least 1 km, a
           moving trace whose length is 60-140 % of the odometer distance is
           accepted when it matches the vehicle start, or, if neither vehicle
           position matches, when it is the only trace of that length. Two
           phones with similar trips are ambiguous and give no trace.
        """
        start_time = FordTriplogRouteTracker._point_time(start)
        end_time = FordTriplogRouteTracker._point_time(end)
        traces = []
        for entity_id in priorities:
            points = [
                point for point in candidates.get(entity_id, [])
                if start_time <= FordTriplogRouteTracker._point_time(point) <= end_time
            ]
            if len(points) < 2:
                continue
            if max(distance_m(points[0], point) for point in points[1:]) < 25:
                continue
            start_ok = distance_m(start, points[0]) <= 250
            end_ok = distance_m(end, points[-1]) <= 250
            if start_ok and end_ok:
                return entity_id, points
            traces.append((entity_id, points, start_ok))

        try:
            distance = float(trip_distance_km) if trip_distance_km is not None else None
        except (TypeError, ValueError):
            distance = None
        if distance is None or distance < 1.0:
            return None, []

        def length_km(points):
            return sum(distance_m(a, b) for a, b in zip(points, points[1:])) / 1000.0

        matching = [
            (entity_id, points, start_ok)
            for entity_id, points, start_ok in traces
            if 0.6 * distance <= length_km(points) <= 1.4 * distance
        ]
        for entity_id, points, start_ok in matching:
            if start_ok:
                _LOGGER.info(
                    "Route Tracker: vehicle end GPS does not match although the "
                    "odometer moved %.1f km; using %s (trace %.1f km)",
                    distance, entity_id, length_km(points),
                )
                return entity_id, points
        if len(matching) == 1:
            entity_id, points, _start_ok = matching[0]
            _LOGGER.info(
                "Route Tracker: vehicle start/end GPS do not match any trace; "
                "using the only trace matching the odometer (%s, %.1f km of "
                "%.1f km)", entity_id, length_km(points), distance,
            )
            return entity_id, points
        if len(matching) > 1:
            _LOGGER.info(
                "Route Tracker: %s traces match the odometer distance but none "
                "matches the vehicle GPS; not choosing a phone", len(matching),
            )
        return None, []

    async def async_finalize(
        self,
        *,
        end_latitude: Any = None,
        end_longitude: Any = None,
        end_timestamp: Any = None,
        trip_distance_km: Any = None,
    ) -> None:
        """Append authoritative Trip end GPS and complete the route."""

        trip_id = self.active_trip_id or self.paused_trip_id
        if trip_id is None:
            return
        # Set when the selected phone trace starts away from the (stale)
        # vehicle start; the coordinator then corrects the trip start.
        self.trace_start_correction = None

        pending_task = self._debounce_task
        if pending_task is not None:
            try:
                await pending_task
            except asyncio.CancelledError:
                pass

        start_point = self.points[0] if self.points else None
        end_added = self._append_external_point(
            end_latitude,
            end_longitude,
            end_timestamp,
        )

        points = list(self.points)
        source_type = self.route_source_type
        if self._uses_two_trackers():
            entity_id = None
            end_point = points[-1] if end_added else None
            if start_point and not end_added and self._last_coordinate == (end_latitude, end_longitude):
                end_point = dict(start_point, timestamp=str(end_timestamp or dt_util.now().isoformat()))
            if start_point and end_point:
                entity_id, selected = self._select_tracker_candidate(
                    self._tracker_candidates, start_point, end_point,
                    self._source_entities(), trip_distance_km,
                )
                if entity_id:
                    # Vehicle positions that do not match the trace are stale
                    # and not part of the drive; the trace decides.
                    points, self.trace_start_correction = (
                        self._route_points_for_trace(start_point, end_point, selected)
                    )
            if entity_id is None:
                source_type = ROUTE_SOURCE_VEHICLE_FALLBACK
            _LOGGER.info("Route Tracker selected %s for trip %s", entity_id or source_type, trip_id)

        created_at = self._route_created_at

        # Optional OSRM matching is deliberately performed only after the
        # authoritative Trip end point has been appended. Raw points always
        # remain the primary stored source and therefore the safe fallback.
        matched_route: dict[str, Any] | None = None
        osrm_match_status = "not_attempted"
        osrm_match_reason: str | None = None
        short_trip = skip_osrm_for_short_trip(
            trip_distance_km, self.osrm_min_trip_distance_km
        )

        if (
            self.osrm_enabled
            and self.osrm_url
            and len(points) >= 2
            and not short_trip
            and source_type != ROUTE_SOURCE_VEHICLE_FALLBACK
            and self._source_rejected_trip_id != trip_id
        ):
            try:
                osrm_client = FordTriplogOSRMClient(
                    self.hass,
                    self.osrm_url,
                    radius_meters=self.osrm_match_radius,
                )
                matched_route = await verified_osrm_match(
                    osrm_client, points, url=self.osrm_url,
                    radius=self.osrm_match_radius,
                )
                osrm_match_status = matched_route.get("coverage_status", "complete")
                osrm_match_reason = matched_route.get("coverage_reason")
                _LOGGER.info(
                    "OSRM matched route for trip %s: raw_points=%s "
                    "matched_points=%s segments=%s distance=%.1fm confidence=%.3f",
                    trip_id, len(points),
                    len(geometry_coordinates(matched_route['geometry'])),
                    matched_route['matched_segments'],
                    matched_route['distance_m'], matched_route['confidence'],
                )
            except RouteMatchRejected as err:
                osrm_match_reason = str(err)
                osrm_match_status = (
                    "incomplete" if (
                        osrm_match_reason.startswith("incomplete_")
                        or osrm_match_reason in {
                            "no_usable_gps_segment", "too_many_gps_gaps"
                        }
                    ) else "rejected"
                )
                if osrm_match_status == "incomplete":
                    _LOGGER.info(
                        "OSRM skipped for trip %s: %s; map shows only "
                        "observed GPS sections (raw GPS retained)", trip_id, err,
                    )
                else:
                    _LOGGER.warning(
                        "OSRM route rejected for trip %s: %s; displaying "
                        "available GPS (raw data unchanged)", trip_id, err,
                    )

            except FordTriplogOSRMError as err:
                osrm_match_status = "error"
                osrm_match_reason = str(err)
                _LOGGER.warning(
                    "OSRM matching failed for trip %s: %s; "
                    "raw route will be used",
                    trip_id,
                    err,
                )
            except Exception:
                osrm_match_status = "error"
                osrm_match_reason = "unexpected_osrm_error"
                _LOGGER.exception(
                    "Unexpected OSRM matching error for trip %s; "
                    "raw route will be used",
                    trip_id,
                )

        if osrm_match_status == "not_attempted":
            if source_type == ROUTE_SOURCE_VEHICLE_FALLBACK:
                osrm_match_status = "unavailable"
                osrm_match_reason = "auxiliary_gps_source_rejected"
            elif not self.osrm_enabled or not self.osrm_url:
                osrm_match_reason = "osrm_disabled"
            elif short_trip:
                osrm_match_status = "skipped"
                osrm_match_reason = "trip_below_osrm_minimum_distance"
                _LOGGER.info(
                    "OSRM skipped for short trip %s: distance=%.1fkm, "
                    "configured_minimum=%.1fkm; raw GPS preserved",
                    trip_id, float(trip_distance_km),
                    self.osrm_min_trip_distance_km,
                )
            else:
                osrm_match_status = "unavailable"
                osrm_match_reason = "insufficient_gps_points"

        # Persist completed state before clearing in-memory recovery data.
        async with self._persist_lock:
            await self.storage.async_save_route(
                trip_id=trip_id,
                source_type=source_type,
                points=points,
                status="completed",
                created_at=created_at,
                matched_route=matched_route,
                osrm_match_status=osrm_match_status,
                osrm_match_reason=osrm_match_reason,
                # Keep the phone traces when none was accepted, so a route
                # can still be recovered or analysed later.
                **(
                    {"tracker_candidates": self._tracker_candidates}
                    if self._uses_two_trackers()
                    and source_type == ROUTE_SOURCE_VEHICLE_FALLBACK
                    and self._tracker_candidates
                    else {}
                ),
            )

        self._cancel_debounce()
        self.active_trip_id = None
        self.paused_trip_id = None
        self.points = []
        self._tracker_candidates = {}
        self._last_coordinate = None
        self._route_created_at = None
        self._last_persist_monotonic = None
        self._provisional_start_trip_id = None
        self._source_rejected_trip_id = None
        self.route_source_type = self.source_type

        _LOGGER.info(
            "Route Tracker saved %s GPS points for trip %s",
            len(points),
            trip_id,
        )

    @staticmethod
    def _osrm_match_is_plausible(
        points: list[dict[str, Any]],
        matched_distance_m: float,
        unmatched_tracepoints: int,
    ) -> bool:
        """Apply conservative sanity checks before accepting OSRM geometry."""

        if matched_distance_m <= 0:
            return False

        if unmatched_tracepoints > max(1, len(points) // 5):
            return False

        # Compare against straight-line distance between the authoritative
        # route endpoints. A road route must not be shorter than this, while
        # an extreme detour usually indicates a bad match.
        try:
            from math import asin, cos, radians, sin, sqrt

            lat1 = radians(float(points[0]["latitude"]))
            lon1 = radians(float(points[0]["longitude"]))
            lat2 = radians(float(points[-1]["latitude"]))
            lon2 = radians(float(points[-1]["longitude"]))

            dlat = lat2 - lat1
            dlon = lon2 - lon1
            a = (
                sin(dlat / 2) ** 2
                + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
            )
            direct_distance_m = 6371000.0 * 2 * asin(sqrt(a))
        except (KeyError, TypeError, ValueError):
            return True

        if direct_distance_m > 100:
            if matched_distance_m < direct_distance_m * 0.95:
                return False
            if matched_distance_m > direct_distance_m * 8.0:
                return False

        return True

    async def async_stop(self) -> None:
        """Compatibility wrapper."""
        await self.async_finalize()

    async def _source_changed(self, event: Event) -> None:
        """Capture one normalized point when the source updates."""

        if self.active_trip_id is None:
            return

        if self._source_rejected_trip_id == self.active_trip_id:
            return

        if self.source_type == ROUTE_SOURCE_ABRP:
            self._schedule_abrp_capture()
            return

        if self._uses_two_trackers():
            state = event.data.get("new_state")
            if state is None or state.entity_id not in self._source_entities():
                return
            coordinates = self._read_coordinates(state)
            if coordinates is None:
                return
            latitude, longitude, timestamp, extras = coordinates
            if not (isfinite(latitude) and isfinite(longitude) and abs(latitude) <= 90 and abs(longitude) <= 180):
                return
            points = self._tracker_candidates.setdefault(state.entity_id, [])
            if points and self._coordinate_from_point(points[-1]) == (latitude, longitude):
                return
            points.append(dict(timestamp=timestamp, latitude=latitude, longitude=longitude, **extras))
            await self._persist_current_route("active", force=False)
            return

        await self._capture_current_point(
            event.data.get("new_state")
        )

    def _schedule_abrp_capture(self) -> None:
        """Debounce split ABRP latitude/longitude state updates."""

        self._cancel_debounce()
        self._debounce_task = self.hass.async_create_task(
            self._debounced_abrp_capture()
        )

    async def _debounced_abrp_capture(self) -> None:
        """Wait briefly for both ABRP coordinate entities to settle."""

        try:
            await asyncio.sleep(ABRP_DEBOUNCE_SECONDS)

            if self.active_trip_id is None:
                return

            await self._capture_current_point()
        except asyncio.CancelledError:
            return
        finally:
            current_task = asyncio.current_task()
            if self._debounce_task is current_task:
                self._debounce_task = None

    def _cancel_debounce(self) -> None:
        """Cancel a pending ABRP coordinate capture."""

        if self._debounce_task is not None:
            if not self._debounce_task.done():
                self._debounce_task.cancel()
            self._debounce_task = None

    def get_last_point(
        self, *, end_state: dict[str, Any] | None = None, end_time: datetime | None = None,
        trip_distance_km: float | None = None,
    ) -> dict[str, Any] | None:
        """Return the latest raw point eligible for this vehicle endpoint."""
        points = self.get_recent_points(
            1, end_state=end_state, end_time=end_time,
            trip_distance_km=trip_distance_km,
        )
        return points[0] if points else None

    def get_recent_points(
        self, limit: int = 8, *,
        end_state: dict[str, Any] | None = None,
        end_time: datetime | None = None,
        trip_distance_km: float | None = None,
    ) -> list[dict[str, Any]]:
        """Return a bounded tail from one recorded source, never live phone GPS.

        In dual mode the phone has to match both vehicle endpoints, just as
        for the map. Without an endpoint, do not guess which phone travelled.
        """
        if limit <= 0:
            return []
        points = self.points
        if self._uses_two_trackers():
            trip_id = self.active_trip_id or self.paused_trip_id
            if (not trip_id or self._source_rejected_trip_id == trip_id
                    or not points or end_state is None or end_time is None):
                return []
            coords = self._coordinate_from_point(end_state)
            if coords is None:
                return []
            latitude, longitude = coords
            if not (abs(latitude) <= 90 and abs(longitude) <= 180):
                return []
            end = dict(latitude=latitude, longitude=longitude, timestamp=end_time.isoformat())
            _, points = self._select_tracker_candidate(
                self._tracker_candidates, points[0], end, self._source_entities(),
                trip_distance_km,
            )
        return [dict(point) for point in points[-min(limit, 8):]]

    @staticmethod
    def _coordinate_from_point(
        point: dict[str, Any],
    ) -> tuple[float, float] | None:
        """Return coordinate tuple from one stored route point."""

        try:
            return (
                float(point["latitude"]),
                float(point["longitude"]),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def _append_external_point(
        self,
        latitude_value: Any,
        longitude_value: Any,
        timestamp_value: Any,
    ) -> bool:
        """Append a Trip start/end point if valid and not duplicated."""

        if latitude_value is None or longitude_value is None:
            return False

        try:
            latitude = float(latitude_value)
            longitude = float(longitude_value)
        except (TypeError, ValueError):
            return False

        coordinate_key = (latitude, longitude)
        if coordinate_key == self._last_coordinate:
            return False

        if isinstance(timestamp_value, datetime):
            timestamp = timestamp_value.isoformat()
        elif timestamp_value:
            timestamp = str(timestamp_value)
        else:
            timestamp = dt_util.now().isoformat()

        self.points.append(
            {
                "timestamp": timestamp,
                "latitude": latitude,
                "longitude": longitude,
            }
        )
        self._last_coordinate = coordinate_key
        return True

    async def _capture_current_point(
        self,
        changed_state: State | None = None,
    ) -> None:
        """Capture and immediately persist one new GPS point."""

        coordinates = self._read_coordinates(changed_state)
        if coordinates is None:
            return

        latitude, longitude, timestamp, extras = coordinates
        coordinate_key = (latitude, longitude)

        if coordinate_key == self._last_coordinate:
            return

        point = {
            "timestamp": timestamp,
            "latitude": latitude,
            "longitude": longitude,
            **extras,
        }

        if self._provisional_start_trip_id == self.active_trip_id:
            correction_result: bool | str | None = False
            callback = self.start_point_correction_callback

            if callback is not None and self.active_trip_id is not None:
                try:
                    correction_result = await callback(
                        self.active_trip_id,
                        dict(point),
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.exception(
                        "Trip start GPS correction callback failed for %s",
                        self.active_trip_id,
                    )
                    correction_result = False

            if correction_result is None:
                # The source event is older than the Trip start. Keep waiting
                # for the first genuinely fresh point and do not add another
                # stale coordinate to the route.
                return

            if correction_result == "reject":
                self.reject_current_source(
                    reason="implausible_trip_start_distance"
                )
                await self._persist_current_route(
                    "active",
                    force=True,
                )
                return

            self._provisional_start_trip_id = None

            if correction_result is True:
                if self.points:
                    self.points[0] = point
                else:
                    self.points.append(point)
                self._last_coordinate = coordinate_key

                await self._persist_current_route(
                    "active",
                    force=True,
                )
                _LOGGER.info(
                    "Route Tracker replaced provisional start for trip %s",
                    self.active_trip_id,
                )
                return

        self.points.append(point)
        self._last_coordinate = coordinate_key

        # Dense sources such as the Home Assistant Companion App can update
        # every few seconds. Keep every point in memory, but avoid rewriting the
        # growing SQLite route payload on every coordinate update.
        persisted = await self._persist_current_route(
            "active",
            force=False,
        )

        if persisted:
            _LOGGER.debug(
                "Route Tracker snapshot persisted: trip=%s points=%s "
                "interval=%ss",
                self.active_trip_id,
                len(self.points),
                int(ROUTE_PERSIST_INTERVAL_SECONDS),
            )

    async def _persist_current_route(
        self,
        status: str,
        *,
        force: bool = True,
    ) -> bool:
        """Persist the current route snapshot atomically.

        Active GPS capture uses ``force=False`` so the growing route payload is
        written at most once per minute. Lifecycle transitions continue to use
        the default ``force=True`` and are therefore saved immediately.
        """

        trip_id = self.active_trip_id or self.paused_trip_id
        if trip_id is None:
            return False

        async with self._persist_lock:
            now_monotonic = time.monotonic()

            if (
                not force
                and self._last_persist_monotonic is not None
                and (
                    now_monotonic - self._last_persist_monotonic
                    < ROUTE_PERSIST_INTERVAL_SECONDS
                )
            ):
                return False

            await self.storage.async_save_route(
                trip_id=trip_id,
                source_type=self.route_source_type,
                points=list(self.points),
                **({"tracker_candidates": self._tracker_candidates} if self._uses_two_trackers() else {}),
                status=status,
                created_at=self._route_created_at,
            )
            self._last_persist_monotonic = time.monotonic()

        return True

    def _read_coordinates(
        self,
        changed_state: State | None = None,
    ) -> tuple[float, float, str, dict[str, float]] | None:
        """Return normalized coordinates from the configured source."""

        if self.source_type == ROUTE_SOURCE_HA_DEVICE_TRACKER:
            state = (
                changed_state
                if changed_state is not None
                and changed_state.entity_id in self._source_entities()
                else self.hass.states.get(self.device_tracker_entity)
                if self.device_tracker_entity
                else None
            )

            if state is None:
                return None

            latitude_value = state.attributes.get("latitude")
            longitude_value = state.attributes.get("longitude")

            if latitude_value is None or longitude_value is None:
                return None

            try:
                latitude = float(latitude_value)
                longitude = float(longitude_value)
            except (TypeError, ValueError):
                return None

            return (
                latitude,
                longitude,
                state.last_updated.isoformat(),
                normalize_tracker_attributes(state.attributes),
            )

        if self.source_type == ROUTE_SOURCE_HA_GEOCODED:
            state = (
                changed_state
                if changed_state is not None
                and changed_state.entity_id == self.geocoded_entity
                else self.hass.states.get(self.geocoded_entity)
                if self.geocoded_entity
                else None
            )

            if state is None:
                return None

            location = state.attributes.get("location")
            if (
                not isinstance(location, (list, tuple))
                or len(location) < 2
            ):
                return None

            try:
                latitude = float(location[0])
                longitude = float(location[1])
            except (TypeError, ValueError):
                return None

            return (
                latitude,
                longitude,
                state.last_updated.isoformat(),
                {},
            )

        latitude_state = (
            self.hass.states.get(self.latitude_entity)
            if self.latitude_entity
            else None
        )
        longitude_state = (
            self.hass.states.get(self.longitude_entity)
            if self.longitude_entity
            else None
        )

        if latitude_state is None or longitude_state is None:
            return None

        try:
            latitude = float(latitude_state.state)
            longitude = float(longitude_state.state)
        except (TypeError, ValueError):
            return None

        pair_delta_seconds = abs(
            (
                latitude_state.last_updated
                - longitude_state.last_updated
            ).total_seconds()
        )

        if pair_delta_seconds > ABRP_MAX_PAIR_DELTA_SECONDS:
            _LOGGER.debug(
                "Route Tracker waiting for synchronized ABRP pair: "
                "delta=%.3fs",
                pair_delta_seconds,
            )
            return None

        timestamp = max(
            latitude_state.last_updated,
            longitude_state.last_updated,
        ).isoformat()

        return latitude, longitude, timestamp, {}
