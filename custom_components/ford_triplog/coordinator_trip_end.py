"""Trip end: finish, trip-end GPS validation and saving.

Mixin for FordTriplogCoordinator. Moved unchanged from coordinator.py
(2.9.0 coordinator split); methods use the coordinator's state via self.
"""
from __future__ import annotations

import logging
import asyncio
from datetime import datetime
from typing import Any
from homeassistant.util import dt as dt_util
from .utils import optional_float
from .route_quality import numeric as gps_numeric

# Log under the coordinator logger so log output stays unchanged.
# An ignition cycle with 0 km shorter than this is not stored as a trip.
IDLE_TRIP_MAX_SECONDS = 300
IDLE_TRIP_MAX_MOVEMENT_M = 250

_LOGGER = logging.getLogger(f"{__package__}.coordinator")

TRIP_END_ODOMETER_TIMEOUT = 30
GPS_UPDATE_TIMEOUT = 60
TRIP_END_GPS_MAX_DISTANCE_METERS = 250
TRIP_END_ROUTE_MAX_AGE_SECONDS = 20
# When no vehicle GPS confirms the trip end, the last phone trace point may be
# this old (the phone loses the fix in a garage, the app reports slowly when
# parking) and must lie this far from the trip start (phone really moved).
TRIP_END_TRACE_MAX_AGE_SECONDS = 300
TRIP_END_TRACE_MIN_START_DISTANCE_METERS = 200
TRIP_END_TRACE_TAIL_POINTS = 30
# A vehicle fix published after ignition OFF still marks the parking spot
# while the odometer has not changed.
TRIP_END_VEHICLE_MAX_LATE_SECONDS = 900


class TripEndMixin:
    """Trip end: finish, trip-end GPS validation and saving."""

    async def finish_trip(self):
        """Pause the trip and capture its end state immediately."""

        # While the Smart Trip timeout saves the previous trip, current_trip
        # temporarily points to that already-ended trip. A rapid ON/OFF edge
        # must not pause or overwrite this archived trip again.
        if self._smart_trip_finalizing:
            _LOGGER.debug(
                "Ignoring ignition OFF during Smart Trip finalization; "
                "previous trip is already ending"
            )
            return

        if self._trip_finishing:
            _LOGGER.debug("Trip finalization already in progress")
            return

        trip = self.current_trip
        if trip is None:
            return

        # Claim finalization before the first await. Route Tracker pause itself
        # performs I/O, so setting this guard afterwards left a small window
        # where a duplicate ignition-off callback could enter as well.
        self._trip_finishing = True

        try:
            if self.route_tracker is not None:
                await self.route_tracker.async_pause()

            if self.smart_trip_timer:
                self.smart_trip_timer.cancel()
                self.smart_trip_timer = None

            _LOGGER.info("Capturing stable trip end state")

            state = await self._wait_for_stable_vehicle_state(
                minimum_odometer=trip.start_odometer,
                timeout=TRIP_END_ODOMETER_TIMEOUT,
            )
            end_time = dt_util.now()
            # Smart Trip keeps a snapshot from the real OFF edge. Reconcile
            # odometer lag and an accurate pre-OFF route point without waiting
            # for the 180s timeout or touching active trips.
            recent_route_points = (
                self.route_tracker.get_recent_points(
                    end_state=state, end_time=end_time,
                    trip_distance_km=self._route_distance_hint(state),
                )
                if self.route_tracker is not None else []
            )
            self._stabilize_parked_position(
                state, route_point=recent_route_points[-1] if recent_route_points else None,
                route_points=recent_route_points, expected_end=end_time,
            )
            address = await self._get_address(state)

            # The trip may have been changed while awaiting FordPass data.
            # Never finalize a different or already-cleared trip.
            if self.current_trip is not trip:
                _LOGGER.debug(
                    "Trip changed while capturing end state; snapshot discarded"
                )
                return

            self.trip_end_state = {
                "odometer": state.get("odometer"),
                "soc": state.get("soc"),
                "latitude": state.get("latitude"),
                "longitude": state.get("longitude"),
                "address": address,
                "end_time": end_time,
                "gps_updated_at": state.get("gps_updated_at"),
                "climate": (
                    await self.climate_tracker.async_end_snapshot(
                        state.get("latitude"), state.get("longitude")
                    )
                    if self.climate_tracker is not None else {}
                ),
            }

            # Smart Trip pauses the captured trip object. The timeout only
            # decides whether this snapshot is finalized or discarded.
            self.trip_pause_data = trip
            self.trip_pause_time = self.hass.loop.time()
            self.trip_end_time = end_time

            recovery_data = trip.to_dict()
            recovery_payload = self._smart_trip_recovery_payload()
            if recovery_payload is not None:
                recovery_data["_smart_trip_recovery"] = recovery_payload

            await self.storage.save_current_trip(recovery_data)

            self.current_trip = None

            _LOGGER.info(
                "Trip paused for Smart Trip (%ss), end SOC=%s, odometer=%s",
                self.smart_trip_timeout,
                self.trip_end_state.get("soc"),
                self.trip_end_state.get("odometer"),
            )

            self.smart_trip_timer = self.hass.loop.call_later(
                self.smart_trip_timeout,
                lambda: self.hass.async_create_task(
                    self._smart_trip_timeout()
                ),
            )
        finally:
            self._trip_finishing = False

    async def _async_discard_idle_trip(self, trip: dict[str, Any]) -> bool:
        """Drop an ignition cycle without driving (live 17.12.2026).

        Ignition ON for a minute to fetch something from the car, while
        preheating, is no trip: 0 km and under IDLE_TRIP_MAX_SECONDS. The
        odometer has 1 km steps, so the stored route decides as well: a
        phone trace that moved more than IDLE_TRIP_MAX_MOVEMENT_M keeps the
        trip.
        """
        distance = optional_float(trip.get("distance_km"))
        duration = optional_float(trip.get("duration_seconds"))
        if distance is None or duration is None:
            return False
        if distance > 0 or duration >= IDLE_TRIP_MAX_SECONDS:
            return False

        trip_id = str(trip.get("trip_id") or "")
        database = getattr(self.storage, "database", None)
        route = (
            await database.load_route(trip_id)
            if database is not None and trip_id
            else None
        )
        points = [
            point for point in (route or {}).get("points") or []
            if isinstance(point, dict)
            and optional_float(point.get("latitude")) is not None
            and optional_float(point.get("longitude")) is not None
        ]
        if len(points) > 1:
            first = points[0]
            moved = max(
                self._distance_meters(
                    float(first["latitude"]), float(first["longitude"]),
                    float(point["latitude"]), float(point["longitude"]),
                )
                for point in points[1:]
            )
            if moved > IDLE_TRIP_MAX_MOVEMENT_M:
                return False

        if database is not None and trip_id:
            await database.delete_route(trip_id)
        _LOGGER.info(
            "Discarded trip %s without driving: %.0f km, %.0f s",
            trip_id, distance, duration,
        )
        return True

    async def _finalize_trip(self, state):
        """Finalize and save trip."""

        if not self.current_trip:
            return

        trip_obj = self.current_trip
        trip = trip_obj.to_dict()

        if await self._async_discard_idle_trip(trip):
            # Otherwise every restart would recover this trip again.
            await self.storage.delete_current_trip()
            return

        # Net battery-energy calculation. A negative value is intentional:
        # the trip ended with more SOC than it started with, so recuperation
        # must reduce aggregate consumption instead of being clipped to zero.
        start_soc_raw = trip.get("start_soc")
        end_soc_raw = trip.get("end_soc")

        try:
            start_soc = (
                float(start_soc_raw)
                if start_soc_raw is not None
                else None
            )
            end_soc = (
                float(end_soc_raw)
                if end_soc_raw is not None
                else None
            )
        except (TypeError, ValueError):
            start_soc = None
            end_soc = None

        if start_soc is not None and end_soc is not None:
            soc_delta = start_soc - end_soc
            trip["energy_used_kwh"] = round(
                (soc_delta / 100) * self.battery_capacity,
                2,
            )
        else:
            trip["energy_used_kwh"] = None

        try:
            distance_km = float(trip.get("distance_km") or 0)
        except (TypeError, ValueError):
            distance_km = 0.0

        trip["consumption_kwh_100km"] = (
            round(
                float(trip["energy_used_kwh"])
                / distance_km
                * 100,
                1,
            )
            if distance_km > 0
            and trip.get("energy_used_kwh") is not None
            else None
        )

        await self.storage.save_trip(trip)
        await self.storage.save_last_trip(trip)
        await self.history.refresh_statistics()

        # Issue #15: rebuild only the local calendar day affected by the
        # newly archived trip. Journey maintenance failures must never undo
        # or block an otherwise successful trip save.
        if self.journey_rebuilder is not None:
            try:
                start_time = dt_util.parse_datetime(
                    str(trip.get("start_time") or "")
                )

                if start_time is None:
                    raise ValueError(
                        "Saved trip has no valid start_time"
                    )

                if start_time.tzinfo is None:
                    start_time = start_time.replace(
                        tzinfo=dt_util.UTC
                    )

                journey_date = dt_util.as_local(start_time).date()

                await self.journey_rebuilder.async_rebuild_journeys(
                    start_date=journey_date,
                    end_date=journey_date,
                )

                _LOGGER.info(
                    "Journey rebuilt automatically for %s after trip %s",
                    journey_date,
                    trip.get("trip_id"),
                )
            except Exception:  # noqa: BLE001
                _LOGGER.exception(
                    "Automatic Journey rebuild failed after trip %s",
                    trip.get("trip_id"),
                )

        await self.storage.delete_current_trip()

        self.last_completed_trip = trip_obj

        _LOGGER.debug(
            "Stored last completed trip %s",
            trip_obj.trip_id,
        )

        self.current_trip = None
        self._trip_start_gps_provisional = None
        self._trip_start_gps_original = None

        self._schedule_coordinator_update(state)

        _LOGGER.info("Trip saved successfully")

    @staticmethod
    def _gps_timestamp_is_newer(
        current_value: Any,
        baseline_value: Any,
    ) -> bool:
        """Return whether the tracker timestamp is newer than the baseline."""

        current = dt_util.parse_datetime(str(current_value or ""))
        baseline = dt_util.parse_datetime(str(baseline_value or ""))

        if current is None:
            return False

        if baseline is None:
            return True

        return current > baseline

    async def _wait_for_fresh_trip_end_gps(
        self,
        baseline_timestamp: Any,
    ) -> dict[str, Any] | None:
        """Wait for a tracker update newer than the captured trip-end GPS."""

        deadline = self.hass.loop.time() + GPS_UPDATE_TIMEOUT

        while True:
            state = self._read_vehicle_state()

            if self._gps_timestamp_is_newer(
                state.get("gps_updated_at"),
                baseline_timestamp,
            ):
                latitude = state.get("latitude")
                longitude = state.get("longitude")

                if latitude is not None and longitude is not None:
                    state["address"] = await self._get_address(state)
                    _LOGGER.info(
                        "Fresh trip-end GPS received: %s, %s (%s)",
                        latitude,
                        longitude,
                        state.get("gps_updated_at"),
                    )
                    return state

                _LOGGER.debug(
                    "Tracker timestamp changed but coordinates are unavailable"
                )

            remaining = deadline - self.hass.loop.time()
            if remaining <= 0:
                _LOGGER.info(
                    "No fresh trip-end GPS received within %ss",
                    GPS_UPDATE_TIMEOUT,
                )
                return None

            # Clear before the second read to avoid missing an update between
            # the initial check and waiting on the event.
            self._gps_update_event.clear()

            state = self._read_vehicle_state()
            if self._gps_timestamp_is_newer(
                state.get("gps_updated_at"),
                baseline_timestamp,
            ):
                continue

            try:
                await asyncio.wait_for(
                    self._gps_update_event.wait(),
                    timeout=remaining,
                )
            except asyncio.TimeoutError:
                _LOGGER.info(
                    "No fresh trip-end GPS received within %ss",
                    GPS_UPDATE_TIMEOUT,
                )
                return None

    async def _apply_trace_start_correction(self, trip) -> None:
        """Use the phone trace start when the vehicle start was stale."""
        correction = getattr(self.route_tracker, "trace_start_correction", None)
        if not correction or trip is None:
            return
        latitude = optional_float(correction.get("latitude"))
        longitude = optional_float(correction.get("longitude"))
        if latitude is None or longitude is None:
            return
        previous = (trip.start_latitude, trip.start_longitude)
        trip.start_latitude = latitude
        trip.start_longitude = longitude
        trip.start_address = await self._get_address(
            {"latitude": latitude, "longitude": longitude}
        )
        _LOGGER.info(
            "Trip start corrected from phone trace: %s -> (%s, %s)",
            previous, latitude, longitude,
        )
        self.route_tracker.trace_start_correction = None

    def _route_distance_hint(self, state: dict[str, Any] | None) -> float | None:
        """Odometer distance of the open or paused trip, for route checks."""
        trip = self.current_trip or self.trip_pause_data
        start = optional_float(getattr(trip, "start_odometer", None))
        end = optional_float((state or {}).get("odometer"))
        if start is None or end is None or end < start:
            return None
        return end - start

    def _moved_apart(self, first: dict[str, Any], second: dict[str, Any]) -> bool:
        """Both positions are known and more than the GPS tolerance apart."""
        values = [
            optional_float(state.get(key))
            for state in (first, second) for key in ("latitude", "longitude")
        ]
        return None not in values and (
            self._distance_meters(*values) > TRIP_END_GPS_MAX_DISTANCE_METERS
        )

    @staticmethod
    def _same_odometer(
        end_state: dict[str, Any], state: dict[str, Any] | None,
    ) -> bool:
        """Both states report the same, known odometer value."""
        if not isinstance(state, dict):
            return False
        end_odometer = optional_float(end_state.get("odometer"))
        odometer = optional_float(state.get("odometer"))
        return (
            end_odometer is not None
            and odometer is not None
            and abs(end_odometer - odometer) < 0.5
        )

    def _vehicle_tracker_is_route_phone(self) -> bool:
        """The configured vehicle position is one of the two route phones.

        Vehicles without their own GPS use a phone as vehicle tracker. When
        the other person drives, that phone stays behind and must not decide
        where the vehicle ended.
        """
        tracker = str((getattr(self, "config", None) or {}).get("tracker") or "")
        phones = getattr(self.route_tracker, "paired_phone_entities", None)
        return bool(tracker and phones and tracker in phones())

    def _trace_trip_end(
        self,
        route_points: list[dict[str, Any]] | None,
        stop_at: datetime | None,
    ) -> dict[str, Any] | None:
        """Newest usable phone trace point as trip end, or None.

        The very last point is often unusable: in a garage or right after
        parking the Companion App reports gps_accuracy 0 (no fix). Earlier
        points of the same tail are used as long as they are recent enough.
        """
        if stop_at is None:
            return None
        trip = self.current_trip
        start_latitude = optional_float(getattr(trip, "start_latitude", None))
        start_longitude = optional_float(getattr(trip, "start_longitude", None))
        if start_latitude is None or start_longitude is None:
            return None
        for route_point in reversed(route_points or []):
            if not isinstance(route_point, dict):
                continue
            latitude = optional_float(route_point.get("latitude"))
            longitude = optional_float(route_point.get("longitude"))
            point_time = dt_util.parse_datetime(
                str(route_point.get("timestamp") or "")
            )
            if latitude is None or longitude is None or point_time is None:
                continue
            if point_time.tzinfo is None:
                point_time = point_time.replace(tzinfo=dt_util.UTC)
            age = (stop_at - point_time).total_seconds()
            if age < -5:
                continue
            if age > TRIP_END_TRACE_MAX_AGE_SECONDS:
                return None
            if "gps_accuracy" in route_point:
                accuracy = gps_numeric(route_point.get("gps_accuracy"))
                if accuracy is None or accuracy <= 0 or accuracy > 35:
                    continue
            # A phone that stayed behind ends where the trip started.
            if self._distance_meters(
                start_latitude, start_longitude, latitude, longitude,
            ) < TRIP_END_TRACE_MIN_START_DISTANCE_METERS:
                return None
            return {**route_point, "latitude": latitude, "longitude": longitude}
        return None

    async def _validate_trip_end_gps(
        self,
        end_state: dict[str, Any],
        fresh_gps_state: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Use the newest valid vehicle/route GPS point as Trip end."""

        route_point = None
        if self.route_tracker is not None:
            route_point = self.route_tracker.get_last_point(
                end_state=end_state,
                end_time=self._normalized_datetime(end_state.get("end_time")),
                trip_distance_km=self._route_distance_hint(end_state),
            )

        route_latitude = (
            route_point.get("latitude")
            if isinstance(route_point, dict)
            else None
        )
        route_longitude = (
            route_point.get("longitude")
            if isinstance(route_point, dict)
            else None
        )
        route_timestamp = (
            route_point.get("timestamp")
            if isinstance(route_point, dict)
            else None
        )

        vehicle_latitude = (
            fresh_gps_state.get("latitude")
            if isinstance(fresh_gps_state, dict)
            else None
        )
        vehicle_longitude = (
            fresh_gps_state.get("longitude")
            if isinstance(fresh_gps_state, dict)
            else None
        )
        vehicle_timestamp = (
            fresh_gps_state.get("gps_updated_at")
            if isinstance(fresh_gps_state, dict)
            else None
        )

        route_time = dt_util.parse_datetime(str(route_timestamp or ""))
        vehicle_time = dt_util.parse_datetime(str(vehicle_timestamp or ""))

        if route_time is not None and route_time.tzinfo is None:
            route_time = route_time.replace(tzinfo=dt_util.UTC)
        if vehicle_time is not None and vehicle_time.tzinfo is None:
            vehicle_time = vehicle_time.replace(tzinfo=dt_util.UTC)

        route_valid = (
            route_latitude is not None
            and route_longitude is not None
        )
        # A delayed/unreliable phone point is not a valid Trip end. This is
        # particularly important when the vehicle has just entered a garage:
        # a recent but 100m-accuracy fix must not override vehicle GPS.
        stop_at = self._normalized_datetime(end_state.get('end_time'))
        if route_valid and stop_at is not None:
            if route_time is None:
                route_valid = False
            else:
                route_age = (stop_at - route_time).total_seconds()
                if route_age < -5 or route_age > TRIP_END_ROUTE_MAX_AGE_SECONDS:
                    route_valid = False
        if route_valid and isinstance(route_point, dict) and 'gps_accuracy' in route_point:
            accuracy = gps_numeric(route_point.get('gps_accuracy'))
            if accuracy is None or accuracy <= 0 or accuracy > 35:
                route_valid = False
        if not route_valid and route_latitude is not None:
            _LOGGER.debug(
                "Ignoring stale/low-accuracy phone Trip-end GPS: %s "
                "accuracy=%s", route_timestamp,
                route_point.get('gps_accuracy') if isinstance(route_point, dict) else None,
            )
        vehicle_valid = (
            vehicle_latitude is not None
            and vehicle_longitude is not None
        )
        # A published REST response does not prove Ford sampled a current
        # location. A stale OEM sample must not overrule an accurate route fix.
        if vehicle_valid and stop_at is not None:
            vehicle_age = (
                (stop_at - vehicle_time).total_seconds()
                if vehicle_time is not None else float("inf")
            )
            late_but_parked = (
                -TRIP_END_VEHICLE_MAX_LATE_SECONDS <= vehicle_age < -60
                and self._same_odometer(end_state, fresh_gps_state)
            )
            if late_but_parked:
                _LOGGER.info(
                    "Trip-end vehicle GPS arrived %.0fs after ignition OFF; "
                    "odometer unchanged, using it as parking position",
                    -vehicle_age,
                )
            elif not (-60 <= vehicle_age <= 180):
                vehicle_valid = False
                _LOGGER.info(
                    "Trip-end vehicle GPS is stale/unconfirmed: age=%.0fs",
                    vehicle_age,
                )


        # With two phones, a trace is only returned when it matches the vehicle
        # position or the odometer. If it ends elsewhere, the odometer has
        # shown that the other phone was driving.
        if (
            vehicle_valid
            and route_latitude is not None
            and route_longitude is not None
            and self._vehicle_tracker_is_route_phone()
            and self._distance_meters(
                float(vehicle_latitude), float(vehicle_longitude),
                float(route_latitude), float(route_longitude),
            ) > TRIP_END_GPS_MAX_DISTANCE_METERS
        ):
            vehicle_valid = False
            _LOGGER.info(
                "Trip-end vehicle position comes from a phone that did not "
                "travel with the vehicle; using the phone trace that matches "
                "the odometer"
            )

        distance: float | None = None
        if route_valid and vehicle_valid:
            try:
                distance = self._distance_meters(
                    float(vehicle_latitude),
                    float(vehicle_longitude),
                    float(route_latitude),
                    float(route_longitude),
                )
            except (TypeError, ValueError):
                distance = None

        # Both sources are available. If they disagree spatially, the vehicle
        # tracker is authoritative: an auxiliary phone/device tracker may not
        # be travelling with the vehicle (for example during a workshop visit).
        # Only when both sources agree within the configured limit does the
        # newer timestamp decide.
        if route_valid and vehicle_valid:
            source_mismatch = (
                distance is not None
                and distance > TRIP_END_GPS_MAX_DISTANCE_METERS
            )

            if source_mismatch:
                end_state["latitude"] = vehicle_latitude
                end_state["longitude"] = vehicle_longitude
                end_state["gps_updated_at"] = vehicle_timestamp
                end_state["address"] = fresh_gps_state.get("address")

                original = self._trip_start_gps_original
                if (
                    isinstance(original, dict)
                    and self.current_trip is not None
                    and str(original.get("trip_id") or "")
                    == str(self.current_trip.trip_id or "")
                ):
                    start_latitude = optional_float(original.get("latitude"))
                    start_longitude = optional_float(original.get("longitude"))
                    if start_latitude is not None and start_longitude is not None:
                        self.current_trip.start_latitude = start_latitude
                        self.current_trip.start_longitude = start_longitude
                        self.current_trip.start_address = await self._get_address(
                            {
                                "latitude": start_latitude,
                                "longitude": start_longitude,
                            }
                        )
                        await self.storage.save_current_trip(
                            self.current_trip.to_dict()
                        )
                        _LOGGER.warning(
                            "Restored original vehicle Trip start for %s "
                            "after Route Tracker source mismatch",
                            self.current_trip.trip_id,
                        )

                if self.route_tracker is not None:
                    self.route_tracker.reject_current_source(
                        reason="vehicle_route_gps_mismatch",
                        start_latitude=(
                            self.current_trip.start_latitude
                            if self.current_trip is not None
                            else None
                        ),
                        start_longitude=(
                            self.current_trip.start_longitude
                            if self.current_trip is not None
                            else None
                        ),
                        start_timestamp=(
                            self.current_trip.start_time
                            if self.current_trip is not None
                            else None
                        ),
                    )

                _LOGGER.warning(
                    "Trip-end GPS sources differ by %.0fm (limit %sm); "
                    "using vehicle GPS and discarding auxiliary route "
                    "points, route=%s vehicle=%s",
                    distance,
                    TRIP_END_GPS_MAX_DISTANCE_METERS,
                    route_timestamp,
                    vehicle_timestamp,
                )
                return end_state

            use_route = (
                route_time is not None
                and (
                    vehicle_time is None
                    or route_time > vehicle_time
                )
            )

            if use_route:
                end_state["latitude"] = route_latitude
                end_state["longitude"] = route_longitude
                end_state["gps_updated_at"] = route_timestamp
                end_state["address"] = await self._get_address(end_state)
                selected = "route tracker"
                selected_time = route_timestamp
            else:
                end_state["latitude"] = vehicle_latitude
                end_state["longitude"] = vehicle_longitude
                end_state["gps_updated_at"] = vehicle_timestamp
                end_state["address"] = fresh_gps_state.get("address")
                selected = "vehicle"
                selected_time = vehicle_timestamp

            _LOGGER.info(
                "Trip-end GPS selection: using newer %s GPS (%s), "
                "route=%s vehicle=%s%s",
                selected,
                selected_time,
                route_timestamp,
                vehicle_timestamp,
                (
                    f", distance={distance:.0f}m"
                    if distance is not None
                    else ""
                ),
            )

            return end_state

        if route_valid:
            end_state["latitude"] = route_latitude
            end_state["longitude"] = route_longitude
            end_state["gps_updated_at"] = route_timestamp
            end_state["address"] = await self._get_address(end_state)

            # Expected with FordPass: the vehicle tracker only updates on
            # ignition changes, so this is the normal path, not a fault.
            _LOGGER.info(
                "Trip-end GPS selection: vehicle GPS unavailable; "
                "using route tracker GPS (%s)",
                route_timestamp,
            )
            return end_state

        if vehicle_valid:
            end_state["latitude"] = vehicle_latitude
            end_state["longitude"] = vehicle_longitude
            end_state["gps_updated_at"] = vehicle_timestamp
            end_state["address"] = fresh_gps_state.get("address")

            _LOGGER.info(
                "Trip-end GPS selection: route tracker GPS unavailable; "
                "using vehicle GPS (%s)",
                vehicle_timestamp,
            )
            return end_state

        # No confirmed vehicle fix and no phone point right at ignition OFF:
        # the vehicle snapshot is the last Ford position, which can be stale
        # (FordPass sometimes reports the previous parking spot). The end of
        # the recorded phone trace is then the better trip end.
        trace_tail = [route_point] if route_point else []
        if self.route_tracker is not None and hasattr(
            self.route_tracker, "get_recent_points"
        ):
            trace_tail = self.route_tracker.get_recent_points(
                TRIP_END_TRACE_TAIL_POINTS,
                end_state=end_state,
                end_time=stop_at,
                trip_distance_km=self._route_distance_hint(end_state),
            ) or trace_tail
        trace_end = self._trace_trip_end(trace_tail, stop_at)
        if trace_end is not None:
            previous = (end_state.get("latitude"), end_state.get("longitude"))
            end_state["latitude"] = trace_end["latitude"]
            end_state["longitude"] = trace_end["longitude"]
            end_state["gps_updated_at"] = trace_end.get("timestamp")
            end_state["address"] = await self._get_address(end_state)
            _LOGGER.info(
                "Trip end corrected from phone trace: %s -> (%s, %s), "
                "trace point %s",
                previous, trace_end["latitude"], trace_end["longitude"],
                trace_end.get("timestamp"),
            )
            return end_state

        # Preserve the ignition-off snapshot as the final fallback rather
        # than deliberately clearing a location that may still be useful.
        _LOGGER.info(
            "Trip-end GPS selection: no newer valid vehicle or route GPS; "
            "keeping ignition-off snapshot"
        )
        return end_state
