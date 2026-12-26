"""Smart Trip: pause after ignition off, timeout and recovery after restart.

Mixin for FordTriplogCoordinator. Moved unchanged from coordinator.py
(2.9.0 coordinator split); methods use the coordinator's state via self.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from homeassistant.util import dt as dt_util

# Log under the coordinator logger so log output stays unchanged.
_LOGGER = logging.getLogger(f"{__package__}.coordinator")


class SmartTripMixin:
    """Smart Trip: pause after ignition off, timeout and recovery after restart."""

    def _smart_trip_recovery_payload(self) -> dict[str, Any] | None:
        """Return JSON-safe Smart Trip pause recovery metadata."""

        if (
            self.trip_pause_data is None
            or self.trip_end_state is None
            or self.trip_end_time is None
        ):
            return None

        end_state = dict(self.trip_end_state)

        end_time_value = end_state.get("end_time")
        if isinstance(end_time_value, datetime):
            end_state["end_time"] = end_time_value.isoformat()

        gps_updated_at = end_state.get("gps_updated_at")
        if isinstance(gps_updated_at, datetime):
            end_state["gps_updated_at"] = gps_updated_at.isoformat()

        deadline = self.trip_end_time + timedelta(
            seconds=self.smart_trip_timeout
        )

        return {
            "paused": True,
            "deadline": deadline.isoformat(),
            "end_state": end_state,
        }

    def _restore_smart_trip_recovery(
        self,
        recovery: dict[str, Any],
    ) -> None:
        """Restore a paused Smart Trip after HA/integration reload."""

        if self.current_trip is None:
            return

        raw_end_state = recovery.get("end_state")
        raw_deadline = recovery.get("deadline")

        if not isinstance(raw_end_state, dict):
            _LOGGER.warning(
                "Smart Trip recovery ignored: end-state snapshot missing"
            )
            return

        deadline = dt_util.parse_datetime(str(raw_deadline or ""))
        end_time = dt_util.parse_datetime(
            str(raw_end_state.get("end_time") or "")
        )

        if deadline is None or end_time is None:
            _LOGGER.warning(
                "Smart Trip recovery ignored: timestamps are invalid"
            )
            return

        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=dt_util.UTC)
        if end_time.tzinfo is None:
            end_time = end_time.replace(tzinfo=dt_util.UTC)

        restored_end_state = dict(raw_end_state)
        restored_end_state["end_time"] = end_time

        self.trip_pause_data = self.current_trip
        self.current_trip = None
        self.trip_end_state = restored_end_state
        self.trip_end_time = end_time

        now = dt_util.now()
        remaining = max(0.0, (deadline - now).total_seconds())
        elapsed = max(
            0.0,
            float(self.smart_trip_timeout) - remaining,
        )
        self.trip_pause_time = self.hass.loop.time() - elapsed

        self.smart_trip_timer = self.hass.loop.call_later(
            remaining,
            lambda: self.hass.async_create_task(
                self._smart_trip_timeout()
            ),
        )

        if remaining <= 0:
            _LOGGER.info(
                "Recovered paused Smart Trip; original timeout already "
                "expired, finalizing now"
            )
        else:
            _LOGGER.info(
                "Recovered paused Smart Trip; %.1fs remaining",
                remaining,
            )

    async def _smart_trip_timeout(self):
        """Finalize a paused trip while preserving any concurrent ignition ON."""

        _LOGGER.info("Smart Trip timeout reached")
        self.smart_trip_timer = None

        if not self.trip_pause_data:
            return

        if self.current_trip:
            _LOGGER.debug("Smart Trip cancelled - trip already resumed")
            return

        if not self.trip_end_state:
            _LOGGER.error(
                "Cannot finalize paused trip: trip end-state snapshot missing"
            )
            return

        self._smart_trip_finalizing = True
        try:
            self.current_trip = self.trip_pause_data
            self.trip_pause_data = None

            end_state = self.trip_end_state
            self.trip_end_state = None

            fresh_gps_state = await self._wait_for_fresh_trip_end_gps(
                end_state.get("gps_updated_at")
            )

            # Keep the vehicle snapshot as the independent endpoint for
            # tracker selection, even if trip-end validation uses a phone fix.
            parking_end_state = dict(end_state)
            end_state = await self._validate_trip_end_gps(
                end_state,
                fresh_gps_state,
            )

            # Temperature and elevation were read at the first end position.
            if self.climate_tracker is not None and self._moved_apart(
                parking_end_state, end_state
            ):
                end_state["climate"] = await self.climate_tracker.async_end_snapshot(
                    end_state.get("latitude"), end_state.get("longitude")
                )

            # After the existing Smart Trip timeout and FordPass GPS wait,
            # reconcile the saved parking fix for the NEXT trip. A fresh,
            # plausible vehicle position wins; if REST is still stale, a
            # validated last Route Tracker point may be used as a fallback.
            # No post-OFF phone movement is accepted by the parking helper.
            recent_route_points = (
                self.route_tracker.get_recent_points(
                    end_state=parking_end_state,
                    end_time=self._normalized_datetime(parking_end_state.get("end_time")),
                    trip_distance_km=self._route_distance_hint(parking_end_state),
                )
                if self.route_tracker is not None else []
            )
            parked_route_point = recent_route_points[-1] if recent_route_points else None
            self._stabilize_parked_position(
                fresh_gps_state or self._read_vehicle_state(),
                route_point=parked_route_point,
                route_points=recent_route_points,
                expected_end=self._normalized_datetime(end_state.get("end_time")),
            )
            _LOGGER.info(
                "Park GPS checked after Smart Trip timeout: "
                "new_vehicle_gps=%s route_point=%s saved_source=%s",
                bool(fresh_gps_state),
                bool(parked_route_point),
                (self._last_parking_position or {}).get("source"),
            )

            self.current_trip.apply_climate(end_state.get("climate"))
            self.current_trip.finish(
                odometer=end_state.get("odometer"),
                soc=end_state.get("soc"),
                latitude=end_state.get("latitude"),
                longitude=end_state.get("longitude"),
                address=end_state.get("address"),
                end_time=end_state.get("end_time"),
            )

            if self.route_tracker is not None:
                await self.route_tracker.async_finalize(
                    end_latitude=end_state.get("latitude"),
                    end_longitude=end_state.get("longitude"),
                    end_timestamp=end_state.get("end_time"),
                    trip_distance_km=self.current_trip.distance_km,
                )
                await self._apply_trace_start_correction(self.current_trip)

            await self._finalize_trip(end_state)
            if self.current_charge is not None:
                async with self._charge_lock:
                    await self._async_correct_charge_position()

            self.trip_pause_time = None
            self.trip_end_time = None
            self.current_trip = None
        finally:
            # _state_changed() updates last_ignition before awaiting start_trip.
            # If ON arrived during this archive, start_trip() could not start
            # normally because current_trip still referred to the old trip.
            self._smart_trip_finalizing = False
            had_deferred_start = self._trip_start_deferred
            self._trip_start_deferred = False
            if self.current_trip is None and (
                had_deferred_start or self.last_ignition
            ):
                latest_ignition = str(
                    self._read_vehicle_state().get("ignition") or ""
                ).strip().lower()
                if latest_ignition in ("on", "true", "1", "running"):
                    _LOGGER.info(
                        "Starting new trip after Smart Trip finalization; "
                        "ignition still ON (deferred=%s)",
                        had_deferred_start,
                    )
                    await self.start_trip()
                elif had_deferred_start:
                    _LOGGER.info(
                        "Deferred trip start cancelled: ignition no longer ON"
                    )
