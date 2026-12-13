"""Parking position at ignition off: capture, confirm and stabilize.

Mixin for FordTriplogCoordinator. Moved unchanged from coordinator.py
(2.9.0 coordinator split); methods use the coordinator's state via self.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from homeassistant.util import dt as dt_util
from .fordpass_gps_timestamp import read_independent_oem_gps_position
from .trip_start_position import parking_snapshot, refresh_parking_snapshot, stabilize_parking_snapshot, confirmed_post_off_oem_parking_fix, pending_ignition_off_parking_snapshot, latest_pre_off_route_point, PARK_OEM_PHONE_MAX_AGE_SECONDS

# Log under the coordinator logger so log output stays unchanged.
_LOGGER = logging.getLogger(f"{__package__}.coordinator")


class ParkingPositionMixin:
    """Parking position at ignition off: capture, confirm and stabilize."""

    def _schedule_parking_position_save(
        self, snapshot: dict[str, Any]
    ) -> None:
        """Write parking fixes in order without blocking ignition events."""
        earlier = self._parking_write_task

        async def _save() -> None:
            if earlier is not None:
                try:
                    await earlier
                except Exception:
                    _LOGGER.exception("Previous parking GPS save failed")
            await self.storage.save_last_parking_position(snapshot)

        self._parking_write_task = self.hass.async_create_task(_save())

    def _capture_ignition_off_parking_position(
        self, state: dict[str, Any], *, at: datetime | None = None
    ) -> None:
        """Keep the last valid vehicle GPS at the ignition-OFF instant."""
        snap = parking_snapshot(
            state, at or dt_util.now(),
            allow_stale=state.get("gps_timestamp_source") in (
                "ford_gps_module", "ford_update_time",
            ),
        )
        if snap is None:
            # A valid FordPass tracker and its VIN-matched GPS sensor can be
            # briefly out of sync at the ignition-OFF edge. Keep an explicitly
            # untrusted OFF candidate so late OEM + pre-OFF route evidence can
            # still correct this Trip's park. Never reuse it as a Trip origin.
            if self._fordpass_gps_sensor_entity and self.current_trip is not None:
                snap = pending_ignition_off_parking_snapshot(
                    state, at or dt_util.now()
                )
            if snap is None:
                _LOGGER.warning(
                    "Ignition OFF parking snapshot missing: no matching "
                    "vehicle GPS/time and no usable pending candidate"
                )
                return
        self._last_parking_position = snap
        # Do not block the ignition transition while SQLite is writing: an
        # immediate ON edge must not be lost waiting for the previous OFF.
        self._schedule_parking_position_save(snap)
        gps_at = self._normalized_datetime(snap.get("gps_updated_at"))
        _LOGGER.info(
            "Ignition OFF parking GPS captured: gps_age=%s odometer=%s "
            "position=%s,%s source=%s gps_time_source=%s",
            (
                f"{(dt_util.now() - gps_at).total_seconds():.0f}s"
                if gps_at is not None else "unknown"
            ),
            snap.get("odometer"), snap.get("latitude"), snap.get("longitude"),
            snap.get("source"), state.get("gps_timestamp_source"),
        )

    def _confirmed_post_off_parking_fix(
        self,
        parking: dict[str, Any] | None,
        state: dict[str, Any],
        *,
        at: datetime,
        route_point: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Verify late parking GPS, including GPS JSON ahead of its tracker.

        Normal vehicle state must still pair VIN GPS JSON and device_tracker
        coordinates. Only for an untrusted ignition-OFF parking anchor may the
        VIN-derived GPS sensor provide an independent candidate; the existing
        strict OEM-time, pre-OFF phone GPS and odometer checks are mandatory.
        """
        confirmed = confirmed_post_off_oem_parking_fix(
            parking, state, at, route_point=route_point,
            allow_delayed_phone=True,
        )
        if confirmed is not None:
            return confirmed
        if not self._fordpass_gps_sensor_entity or not isinstance(parking, dict):
            return None
        if parking.get("source") not in (
            "vehicle_tracker_stale_ignition_off",
            "vehicle_tracker_pending_ignition_off",
        ):
            return None
        sensor = self.hass.states.get(self._fordpass_gps_sensor_entity)
        if sensor is None or sensor.state in ("unknown", "unavailable"):
            return None
        sensor_state = read_independent_oem_gps_position(
            dict(sensor.attributes), at,
        )
        if sensor_state is None:
            return None
        sensor_state["odometer"] = state.get("odometer")
        confirmed = confirmed_post_off_oem_parking_fix(
            parking, sensor_state, at, route_point=route_point,
            allow_delayed_phone=True,
        )
        if confirmed is not None:
            confirmed["source"] = "ford_gps_sensor_route_confirmed_post_off"
        return confirmed

    def _stabilize_parked_position(
        self, stable_state: dict[str, Any], *,
        route_point: dict[str, Any] | None = None,
        route_points: list[dict[str, Any]] | None = None,
        expected_end: datetime | None = None,
    ) -> None:
        """Save stabilized end odometer and corroborated vehicle/route GPS."""
        if self.last_ignition:
            return
        parking = self._last_parking_position
        if not isinstance(parking, dict):
            return
        off_time = self._normalized_datetime(parking.get('ignition_off_at'))
        if off_time is None or (
            expected_end is not None
            and abs((expected_end - off_time).total_seconds()) > 90
        ):
            return
        updated = stabilize_parking_snapshot(
            parking, stable_state, dt_util.now(),
            route_point=route_point, route_points=route_points,
        )
        # A VIN-paired OEM fix can arrive just after ignition OFF. Only
        # promote an otherwise untrusted stale anchor when the recorded
        # route endpoint independently confirms the fresh Ford position.
        off_at = self._normalized_datetime(parking.get("ignition_off_at"))
        pre_off_point = latest_pre_off_route_point(
            route_points, off_at,
            max_age_seconds=PARK_OEM_PHONE_MAX_AGE_SECONDS,
        )
        confirmed = self._confirmed_post_off_parking_fix(
            updated or parking, stable_state,
            at=dt_util.now(), route_point=pre_off_point,
        )
        if confirmed is not None:
            updated = confirmed
        elif parking.get("source") in (
            "vehicle_tracker_stale_ignition_off",
            "vehicle_tracker_pending_ignition_off",
        ):
            # A concise rejection breadcrumb is useful in the real HA runtime;
            # it does not belong to the pure-function R5 coordinator replay.
            route_at = self._normalized_datetime(
                pre_off_point.get("timestamp")
            ) if isinstance(pre_off_point, dict) else None
            _LOGGER.debug(
                "Post-OFF OEM parking not confirmed: phone_age=%s "
                "phone_accuracy=%s phone_speed=%s state_source=%s "
                "old_odometer=%s new_odometer=%s",
                round((off_at - route_at).total_seconds(), 1)
                if off_at is not None and route_at is not None else None,
                pre_off_point.get("gps_accuracy")
                if isinstance(pre_off_point, dict) else None,
                pre_off_point.get("speed")
                if isinstance(pre_off_point, dict) else None,
                stable_state.get("gps_timestamp_source"),
                parking.get("odometer"), stable_state.get("odometer"),
            )
        if updated is None:
            return
        self._last_parking_position = updated
        self._schedule_parking_position_save(updated)
        _LOGGER.info(
            "Stabilized parking anchor: source=%s odometer=%s gps=%s "
            "position=%s,%s",
            updated.get('source'), updated.get('odometer'),
            updated.get('gps_updated_at'),
            updated.get('latitude'), updated.get('longitude'),
        )

    def _refresh_parked_position(
        self, state: dict[str, Any]
    ) -> None:
        """Accept new post-OFF GPS only with strict route/OEM corroboration."""
        parking = self._last_parking_position
        off_at = self._normalized_datetime(
            parking.get("ignition_off_at")
        ) if isinstance(parking, dict) else None
        recent_points = (
            self.route_tracker.get_recent_points(
                end_state=self.trip_end_state or state, end_time=off_at,
            )
            if self.route_tracker is not None else []
        )
        pre_off_point = latest_pre_off_route_point(
            recent_points, off_at,
            max_age_seconds=PARK_OEM_PHONE_MAX_AGE_SECONDS,
        )
        confirmed = self._confirmed_post_off_parking_fix(
            parking, state, at=dt_util.now(), route_point=pre_off_point,
        )
        refreshed = confirmed or refresh_parking_snapshot(
            self._last_parking_position, state, dt_util.now()
        )
        if refreshed is None:
            return
        self._last_parking_position = refreshed
        self._schedule_parking_position_save(refreshed)
        _LOGGER.info(
            "Post-OFF vehicle parking GPS saved: source=%s "
            "position=%s,%s odometer=%s oem_gps=%s",
            refreshed.get('source'),
            refreshed.get('latitude'), refreshed.get('longitude'),
            refreshed.get('odometer'), refreshed.get('gps_updated_at'),
        )
