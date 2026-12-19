"""Trip start: origin selection, stale-GPS checks and route-tracker starts.

Mixin for FordTriplogCoordinator. Moved unchanged from coordinator.py
(2.9.0 coordinator split); methods use the coordinator's state via self.
"""
from __future__ import annotations

import logging
from typing import Any
from homeassistant.util import dt as dt_util
from .trip import Trip
from .utils import optional_float
from .trip_start_position import coordinates as valid_gps_coordinates, parking_anchor, verified_charging_origin

# Log under the coordinator logger so log output stays unchanged.
_LOGGER = logging.getLogger(f"{__package__}.coordinator")

TRIP_START_GPS_CORRECTION_WINDOW_SECONDS = 60
TRIP_START_GPS_CORRECTION_DISTANCE_METERS = 250
TRIP_START_GPS_FRESH_TOLERANCE_SECONDS = 5
TRIP_START_GPS_MAX_PLAUSIBLE_SPEED_MPS = 60.0
TRIP_START_GPS_PLAUSIBILITY_BUFFER_METERS = 250
TRIP_START_CORROBORATION_SECONDS = 2.0
TRIP_START_CORROBORATION_RADIUS_METERS = 40.0
TRIP_START_ZONE_MAX_GPS_AGE_SECONDS = 12 * 3600


class TripStartMixin:
    """Trip start: origin selection, stale-GPS checks and route-tracker starts."""

    def _start_within_known_zone(self, state: dict[str, Any]) -> str | None:
        """Recognize an ignition-ON position within a configured HA zone."""
        coords = valid_gps_coordinates(state)
        gps_time = self._normalized_datetime(state.get("gps_updated_at"))
        if coords is None or gps_time is None:
            return None
        gps_age = (dt_util.now() - gps_time).total_seconds()
        if gps_age < -60 or gps_age > TRIP_START_ZONE_MAX_GPS_AGE_SECONDS:
            return None
        for zone in self.hass.states.async_all("zone"):
            zone_coords = valid_gps_coordinates(dict(zone.attributes))
            zone_radius = optional_float(zone.attributes.get("radius"))
            if zone_coords is None or zone_radius is None or zone_radius <= 0:
                continue
            if self._distance_meters(*coords, *zone_coords) <= zone_radius:
                return zone.entity_id
        return None

    def _select_trip_start_gps(
        self, state: dict[str, Any]
    ) -> tuple[dict[str, Any], bool, str]:
        """Use the saved parking GPS as the immutable start of a new Trip.

        FordPass REST can report an ignition edge up to two minutes late. The
        live vehicle coordinate may already be on the road, while a zone center
        is not the car's real parked position. Use a validated OFF snapshot
        first; never replace it with a later route or REST reading.
        """
        chosen = dict(state)
        now = dt_util.now()

        anchor, reason = parking_anchor(
            state, self._last_parking_position, now
        )
        if anchor is not None:
            source = str(anchor.get("source") or "parking_snapshot")
            chosen["latitude"] = anchor["latitude"]
            chosen["longitude"] = anchor["longitude"]
            chosen["gps_updated_at"] = anchor.get("gps_updated_at")
            # Even the initial ignition-OFF snapshot is a better origin than
            # the moving/late REST position once position and odometer agree.
            return chosen, True, f"parking_gps:{source}:{reason}"

        # A recently verified charging location is the fallback if there is
        # no usable parked fix. It never overrides a valid parking snapshot.
        charge = self.current_charge
        if charge is not None:
            charger_fix = verified_charging_origin(
                state,
                {
                    "charging_site_id": charge.charging_site_id,
                    "charging_site_distance_m": charge.charging_site_distance_m,
                    "start_latitude": charge.start_latitude,
                    "start_longitude": charge.start_longitude,
                    "detected_start_time": charge.detected_start_time,
                    "start_time": charge.start_time,
                },
                now,
            )
            if charger_fix is not None:
                chosen.update(charger_fix)
                return chosen, True, "fallback_verified_charging_site"

        # Home/Work is a classification, never an artificial GPS start point.
        zone_id = self._start_within_known_zone(state)
        if zone_id is not None:
            _LOGGER.debug(
                "Trip starts in %s without a usable saved parking GPS: %s",
                zone_id, reason,
            )
            return chosen, False, f"fallback_vehicle_in_zone:{zone_id}:{reason}"

        return chosen, False, f"fallback_vehicle:{reason}"

    def _trip_start_gps_is_stale(
        self,
        trip: Trip,
        state: dict[str, Any],
        *,
        protected: bool = False,
    ) -> bool:
        """Never allow an auxiliary route fix to displace a parked origin."""

        latitude = optional_float(state.get("latitude"))
        longitude = optional_float(state.get("longitude"))
        start_time = self._normalized_datetime(trip.start_time)
        gps_time = self._normalized_datetime(state.get("gps_updated_at"))

        self._trip_start_gps_provisional = None
        self._trip_start_gps_original = None
        if latitude is not None and longitude is not None:
            self._trip_start_gps_original = {
                "trip_id": trip.trip_id,
                "latitude": latitude, "longitude": longitude,
                "start_time": trip.start_time,
                "gps_updated_at": state.get("gps_updated_at"),
            }

        if protected:
            _LOGGER.debug(
                "Trip start GPS protected by parking/zone anchor: trip=%s",
                trip.trip_id,
            )
            return False

        if (
            latitude is None
            or longitude is None
            or start_time is None
            or gps_time is None
        ):
            return False

        age_seconds = (start_time - gps_time).total_seconds()
        # A fresh HA last_updated timestamp can still describe an old Ford
        # backend GPS sample. Treat all *unprotected* vehicle origins as
        # provisional so the existing narrowly corroborated route correction
        # can examine them. Never infer freshness from REST polling alone.
        if age_seconds < -TRIP_START_GPS_FRESH_TOLERANCE_SECONDS:
            return False

        self._trip_start_gps_provisional = {
            "trip_id": trip.trip_id,
            "latitude": latitude,
            "longitude": longitude,
            "start_time": trip.start_time,
            "gps_updated_at": state.get("gps_updated_at"),
        }
        self._trip_start_gps_original = dict(self._trip_start_gps_provisional)

        _LOGGER.info(
            "Trip start vehicle GPS is unverified (HA age %.0fs); marking "
            "start provisional for %ss",
            age_seconds,
            TRIP_START_GPS_CORRECTION_WINDOW_SECONDS,
        )
        return True

    async def async_handle_route_start_candidate(
        self,
        trip_id: str,
        point: dict[str, Any],
    ) -> bool | str | None:
        """Correct one stale Trip start from the first fresh route point.

        ``True`` means the provisional start was replaced, ``False`` means the
        first fresh point confirmed/resolved it without replacement, ``None``
        asks the Route Tracker to keep waiting for a fresh point, and
        ``"reject"`` means the auxiliary route source is implausibly far
        from the vehicle and must be ignored for the rest of this Trip.
        """

        provisional = self._trip_start_gps_provisional
        if not isinstance(provisional, dict):
            return False

        if str(provisional.get("trip_id") or "") != str(trip_id):
            return False

        trip = self.current_trip
        if trip is None or str(trip.trip_id or "") != str(trip_id):
            return None

        start_time = self._normalized_datetime(trip.start_time)
        point_time = self._normalized_datetime(point.get("timestamp"))

        if start_time is None or point_time is None:
            return None

        delta_seconds = (point_time - start_time).total_seconds()

        # Ignore a source value that is itself older than the Trip start.
        # A small tolerance avoids rejecting near-simultaneous HA updates.
        if delta_seconds < -TRIP_START_GPS_FRESH_TOLERANCE_SECONDS:
            return None

        if delta_seconds > TRIP_START_GPS_CORRECTION_WINDOW_SECONDS:
            self._trip_start_gps_provisional = None
            _LOGGER.debug(
                "Trip start GPS correction window expired for trip %s",
                trip_id,
            )
            return False

        latitude = optional_float(point.get("latitude"))
        longitude = optional_float(point.get("longitude"))
        original_latitude = optional_float(provisional.get("latitude"))
        original_longitude = optional_float(provisional.get("longitude"))

        if (
            latitude is None
            or longitude is None
            or original_latitude is None
            or original_longitude is None
        ):
            return None

        distance = self._distance_meters(
            original_latitude,
            original_longitude,
            latitude,
            longitude,
        )

        # The first fresh point is close enough to the stale vehicle position:
        # keep the original Trip start and stop looking for another correction.
        if distance <= TRIP_START_GPS_CORRECTION_DISTANCE_METERS:
            self._trip_start_gps_provisional = None
            _LOGGER.info(
                "Fresh route GPS confirmed provisional Trip start %s "
                "(distance %.0fm)",
                trip_id,
                distance,
            )
            return False

        # A detached phone/device tracker can be many kilometres away while
        # the vehicle is moved independently (for example during a workshop
        # visit). Do not let such a point replace the authoritative vehicle
        # start. Allow generous physically plausible movement since the last
        # vehicle GPS update before declaring the route source detached.
        vehicle_gps_time = self._normalized_datetime(
            provisional.get("gps_updated_at")
        )
        elapsed_from_vehicle_gps = (
            max(0.0, (point_time - vehicle_gps_time).total_seconds())
            if vehicle_gps_time is not None
            else max(0.0, delta_seconds)
        )
        plausible_distance = max(
            float(TRIP_START_GPS_CORRECTION_DISTANCE_METERS),
            (
                elapsed_from_vehicle_gps
                * TRIP_START_GPS_MAX_PLAUSIBLE_SPEED_MPS
                + TRIP_START_GPS_PLAUSIBILITY_BUFFER_METERS
            ),
        )

        if distance > plausible_distance:
            self._trip_start_gps_provisional = None
            _LOGGER.warning(
                "Route Tracker start differs implausibly from vehicle GPS "
                "for trip %s: %.0fm > %.0fm plausible limit; keeping "
                "vehicle start and rejecting auxiliary route source",
                trip_id,
                distance,
                plausible_distance,
            )
            return "reject"

        # A route point that arrives after ignition ON can already be far
        # along the road. Do not turn that first moving point into the trip
        # origin merely because the vehicle GPS was 61 seconds old. Allow a
        # large correction only when an independent, fresh vehicle GPS fix
        # corroborates it practically at ignition ON and the odometer has
        # not increased. Keep the route for distance tracking in either case.
        vehicle_state = self._read_vehicle_state()
        vehicle_coords = valid_gps_coordinates(vehicle_state)
        vehicle_at = self._normalized_datetime(vehicle_state.get("gps_updated_at"))
        current_odo = optional_float(vehicle_state.get("odometer"))
        odo_unchanged = (
            self._trip_start_odometer is not None
            and current_odo is not None
            and abs(current_odo - self._trip_start_odometer) < 0.1
        )
        vehicle_fresh_at_start = (
            vehicle_at is not None
            and -TRIP_START_GPS_FRESH_TOLERANCE_SECONDS
            <= (vehicle_at - start_time).total_seconds()
            <= TRIP_START_CORROBORATION_SECONDS
        )
        corroborated = (
            delta_seconds <= TRIP_START_CORROBORATION_SECONDS
            and odo_unchanged and vehicle_fresh_at_start
            and vehicle_coords is not None
            and self._distance_meters(*vehicle_coords, latitude, longitude)
            <= TRIP_START_CORROBORATION_RADIUS_METERS
        )
        if not corroborated:
            self._trip_start_gps_provisional = None
            _LOGGER.info(
                "Retaining original trip start GPS for %s: route point %.0fm "
                "away at +%.1fs (moving/uncorroborated GPS cannot replace origin)",
                trip_id, distance, delta_seconds,
            )
            return False

        trip.start_latitude = latitude
        trip.start_longitude = longitude
        trip.start_address = await self._get_address(
            {
                "latitude": latitude,
                "longitude": longitude,
            }
        )

        await self.storage.save_current_trip(trip.to_dict())
        self._trip_start_gps_provisional = None

        _LOGGER.info(
            "Corrected stale Trip start GPS for %s: %.0fm difference; "
            "using fresh route point %s",
            trip_id,
            distance,
            point.get("timestamp"),
        )

        return True

    async def start_trip(self, *, ignore_plug: bool = False):
        # The Smart Trip timeout temporarily places the old trip back into
        # current_trip while saving it. A new ignition edge during this window
        # belongs to a *new* trip, not the one being finalized.
        if self._smart_trip_finalizing:
            self._trip_start_deferred = True
            _LOGGER.info(
                "Ignition ON during Smart Trip finalization; "
                "deferring new trip start until archive completes"
            )
            return

        # Ignition ON while plugged in (for example heating while charging)
        # is not driving. Neither start a trip nor resume a paused one; the
        # coordinator starts it when the cable is removed.
        if not ignore_plug and self._vehicle_plugged_in():
            if not self._trip_start_waiting_for_unplug:
                _LOGGER.info(
                    "Ignition ON while plugged in or charging; trip starts "
                    "when the vehicle is unplugged"
                )
            self._trip_start_waiting_for_unplug = True
            self._trip_start_waiting_odometer = optional_float(
                self._read_vehicle_state().get("odometer")
            )
            return
        self._trip_start_waiting_for_unplug = False

        # Smart Trip: Resume paused trip
        if self.trip_pause_data is not None:
            
            if self.smart_trip_timer:
                self.smart_trip_timer.cancel()
                self.smart_trip_timer = None

            self.current_trip = self.trip_pause_data
            self.trip_pause_data = None
            self.trip_pause_time = None
            self.trip_end_time = None
            self.trip_end_state = None
           
            if self.route_tracker is not None and self.current_trip.trip_id:
                await self.route_tracker.async_start(
                    self.current_trip.trip_id
                )

            await self.storage.save_current_trip(
                self.current_trip.to_dict()
            )           

            self._schedule_coordinator_update(
                self._read_vehicle_state()
            )

            _LOGGER.info("Smart Trip resumed")
            return
    
        if self.current_trip:
                return

        state = self._read_vehicle_state()
        self._trip_start_odometer = optional_float(state.get("odometer"))
        raw_start_coord = valid_gps_coordinates(state)
        state, protected_start, origin_reason = self._select_trip_start_gps(state)
        self._trip_start_position_locked = protected_start
        _LOGGER.info(
            "Trip origin selected: source=%s protected=%s gps=%s "
            "selected=%s raw_vehicle=%s parking_source=%s",
            origin_reason, protected_start, state.get("gps_updated_at"),
            valid_gps_coordinates(state), raw_start_coord,
            (self._last_parking_position or {}).get('source'),
        )
        addr = await self._get_address(state)

        self.current_trip = Trip(
            battery_capacity_kwh=self.battery_capacity,
        )
        self.current_trip.start(
            odometer=state.get("odometer"),
            soc=state.get("soc"),
            latitude=state.get("latitude"),
            longitude=state.get("longitude"),
            address=addr,
        )

        if self.climate_tracker is not None:
            climate = await self.climate_tracker.async_start_snapshot(
                state.get("latitude"), state.get("longitude")
            )
            self.current_trip.apply_climate(climate)
            _LOGGER.info("Trip climate at start: %s", climate)

        provisional_start = self._trip_start_gps_is_stale(
            self.current_trip,
            state,
            protected=protected_start,
        )

        if self.route_tracker is not None and self.current_trip.trip_id:
            await self.route_tracker.async_start(
                self.current_trip.trip_id,
                start_latitude=state.get("latitude"),
                start_longitude=state.get("longitude"),
                # This point represents our *inferred* origin at ignition
                # ON, not a historical route sample at the parked GPS time.
                start_timestamp=self.current_trip.start_time,
                provisional_start=provisional_start,
            )

        await self.storage.save_current_trip(self.current_trip.to_dict())
