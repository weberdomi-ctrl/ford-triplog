"""Charge sessions: start, live snapshots, energy, finish and trip linking.

Mixin for FordTriplogCoordinator. Moved unchanged from coordinator.py
(2.9.0 coordinator split); methods use the coordinator's state via self.
"""
from __future__ import annotations

import logging
import asyncio
from datetime import datetime
from typing import Any
from homeassistant.util import dt as dt_util
from .energy_plausibility import plausible_vehicle_energy
from .trip import Trip
from .charge import Charge
from .utils import optional_float

# Log under the coordinator logger so log output stays unchanged.
_LOGGER = logging.getLogger(f"{__package__}.coordinator")

CHARGE_START_SOC_RECHECK_AC_SECONDS = 120
CHARGE_START_SOC_RECHECK_DC_SECONDS = 30
CHARGE_START_SOC_TYPE_WAIT_SECONDS = 30
CHARGE_START_SOC_TYPE_POLL_SECONDS = 5
MAX_LINK_TIME_SECONDS = 1800
MAX_LINK_DISTANCE_METERS = 300

# Charging counter below this share of the power-curve energy: use the curve.
CURVE_PREFERRED_BELOW_RATIO = 0.85


class ChargeSessionMixin:
    """Charge sessions: start, live snapshots, energy, finish and trip linking."""

    @staticmethod
    def _charging_attribute(
        attributes: dict[str, Any],
        *names: str,
    ) -> Any:
        """Return a charging attribute independent of Ford key casing."""

        if not attributes:
            return None

        normalized = {
            "".join(
                char for char in str(key).lower() if char.isalnum()
            ): value
            for key, value in attributes.items()
        }
        for name in names:
            key = "".join(
                char for char in str(name).lower() if char.isalnum()
            )
            if key in normalized:
                return normalized[key]
        return None

    @staticmethod
    def _normalize_charging_type(value: Any) -> str | None:
        """Return one useful normalized charging type."""

        normalized = str(value or "").strip().upper()
        if normalized in {"", "UNKNOWN", "UNAVAILABLE", "NONE", "NULL"}:
            return None
        return normalized

    @staticmethod
    def _normalize_plug_connected(value: Any) -> bool | None:
        """Return a stable boolean for the optional EV plug-state sensor."""

        normalized = str(value or "").strip().upper().replace("-", "_")
        if normalized in {
            "",
            "UNKNOWN",
            "UNAVAILABLE",
            "UNSUPPORTED",
            "NONE",
            "NULL",
        }:
            return None
        if normalized in {
            "CONNECTED",
            "PLUGGED",
            "PLUGGED_IN",
            "PLUGGEDIN",
            "ON",
            "TRUE",
            "1",
        }:
            return True
        if normalized in {
            "DISCONNECTED",
            "UNPLUGGED",
            "NOT_CONNECTED",
            "NOT_PLUGGED_IN",
            "NOTPLUGGEDIN",
            "OFF",
            "FALSE",
            "0",
        }:
            return False
        return None

    async def _try_link_charge_to_trip(
        self,
        state: dict[str, Any],
    ) -> None:
        """Link the current charge to a plausible preceding trip."""

        charge = self.current_charge
        if charge is None:
            return

        trip: Trip | None = None
        trip_end_time = None
        trip_end_latitude = None
        trip_end_longitude = None
        trip_source = None

        # A charge commonly starts before the Smart Trip timeout has expired.
        # In that case the preceding trip is paused and its real end values are
        # held in trip_end_state rather than in the Trip object itself.
        if self.trip_pause_data is not None and self.trip_end_state is not None:
            trip = self.trip_pause_data
            trip_end_time = self.trip_end_state.get("end_time")
            trip_end_latitude = self.trip_end_state.get("latitude")
            trip_end_longitude = self.trip_end_state.get("longitude")
            trip_source = "paused"
        elif self.last_completed_trip is not None:
            trip = self.last_completed_trip
            trip_end_time = trip.end_time
            trip_end_latitude = trip.end_latitude
            trip_end_longitude = trip.end_longitude
            trip_source = "completed"

        if trip is None:
            _LOGGER.debug("No preceding trip available for charge linking")
            return

        if not trip.trip_id or not trip_end_time:
            _LOGGER.debug(
                "Preceding trip has no ID or end time; charge not linked"
            )
            return

        if isinstance(trip_end_time, datetime):
            parsed_trip_end = trip_end_time
        else:
            parsed_trip_end = dt_util.parse_datetime(str(trip_end_time))

        charge_start = dt_util.parse_datetime(charge.start_time or "")

        if parsed_trip_end is None or charge_start is None:
            _LOGGER.debug(
                "Trip or charge timestamp could not be parsed; charge not linked"
            )
            return

        time_difference = (charge_start - parsed_trip_end).total_seconds()

        if time_difference < 0:
            _LOGGER.debug(
                "Charge started before trip ended (%ss); charge not linked",
                round(time_difference),
            )
            return

        if time_difference > MAX_LINK_TIME_SECONDS:
            _LOGGER.debug(
                "Trip link rejected: time difference %ss exceeds %ss",
                round(time_difference),
                MAX_LINK_TIME_SECONDS,
            )
            return

        coordinates = (
            trip_end_latitude,
            trip_end_longitude,
            state.get("latitude"),
            state.get("longitude"),
        )

        if any(value is None for value in coordinates):
            _LOGGER.debug(
                "Trip or charge coordinates missing; charge not linked"
            )
            return

        try:
            distance = self._distance_meters(
                float(trip_end_latitude),
                float(trip_end_longitude),
                float(state["latitude"]),
                float(state["longitude"]),
            )
        except (TypeError, ValueError):
            _LOGGER.debug(
                "Trip or charge coordinates invalid; charge not linked"
            )
            return

        if distance > MAX_LINK_DISTANCE_METERS:
            _LOGGER.debug(
                "Trip link rejected: distance %.0fm exceeds %sm",
                distance,
                MAX_LINK_DISTANCE_METERS,
            )
            return

        charge.trip_id = trip.trip_id
        charge.previous_trip_id = trip.trip_id

        trip.next_charge_id = charge.charge_id
        trip.next_charge_start = charge.start_time

        # Keep recovery data synchronized while the Smart Trip timer is still
        # running. The final archived trip will retain the same references.
        if trip_source == "paused":
            await self.storage.save_current_trip(trip.to_dict())

        _LOGGER.info(
            "Linked charge %s to %s trip %s (%.0fs, %.0fm)",
            charge.charge_id,
            trip_source,
            trip.trip_id,
            time_difference,
            distance,
        )

    def _cancel_charge_start_soc_recheck(self) -> None:
        """Cancel a pending charging-start SOC recheck."""

        task = self._charge_start_soc_task
        if task is not None and not task.done():
            task.cancel()
        self._charge_start_soc_task = None

    def _schedule_charge_start_soc_recheck(
        self,
        charge_id: str | None,
    ) -> None:
        """Schedule the post-start SOC check for one charging session."""

        if not charge_id:
            return

        self._cancel_charge_start_soc_recheck()
        self._charge_start_soc_task = self.hass.async_create_task(
            self._async_recheck_charge_start_soc(str(charge_id)),
            name=f"ford_triplog_charge_soc_recheck_{charge_id}",
        )

    async def _async_recheck_charge_start_soc(
        self,
        charge_id: str,
    ) -> None:
        """Recheck SOC after charging has actually entered IN_PROGRESS."""

        task = asyncio.current_task()
        started_monotonic = self.hass.loop.time()

        try:
            charging_type = None

            # Ford may publish IN_PROGRESS before ChargingType. Give the same
            # charging entity a short window to expose AC_BASIC/DC_FAST first.
            while True:
                charge = self.current_charge
                if charge is None or str(charge.charge_id) != charge_id:
                    return

                state = self._read_vehicle_state()
                if str(state.get("charging") or "").strip().upper() != "IN_PROGRESS":
                    return

                charging_type = self._normalize_charging_type(
                    state.get("charging_type")
                )
                if charging_type in {"AC_BASIC", "DC_FAST"}:
                    charge.charging_type = charging_type
                    break

                elapsed = self.hass.loop.time() - started_monotonic
                if elapsed >= CHARGE_START_SOC_TYPE_WAIT_SECONDS:
                    break

                await asyncio.sleep(CHARGE_START_SOC_TYPE_POLL_SECONDS)

            if charging_type == "AC_BASIC":
                target_delay = CHARGE_START_SOC_RECHECK_AC_SECONDS
            elif charging_type == "DC_FAST":
                target_delay = CHARGE_START_SOC_RECHECK_DC_SECONDS
            else:
                # Without a reliable type we still retain one later SOC value
                # for diagnostics, but do not replace the primary start SOC.
                target_delay = CHARGE_START_SOC_RECHECK_AC_SECONDS

            elapsed = self.hass.loop.time() - started_monotonic
            if elapsed < target_delay:
                await asyncio.sleep(target_delay - elapsed)

            charge = self.current_charge
            if charge is None or str(charge.charge_id) != charge_id:
                return

            state = self._read_vehicle_state()
            if str(state.get("charging") or "").strip().upper() != "IN_PROGRESS":
                return

            charging_type = (
                self._normalize_charging_type(state.get("charging_type"))
                or charging_type
                or charge.charging_type
            )
            if charging_type:
                charge.charging_type = charging_type

            self._capture_live_charging_snapshot(charge, state)

            observed_soc = optional_float(state.get("charging_soc"))
            if observed_soc is None:
                observed_soc = optional_float(state.get("soc"))
            if observed_soc is None:
                return

            charge.stabilized_start_soc = observed_soc
            charge.stabilized_start_soc_time = dt_util.now().isoformat()

            # AC_BASIC can use the two-minute value as the local start SOC.
            # At 11 kW only about 0.37 kWh is transferred in two minutes, so
            # multi-percent changes are dominated by the BMS SOC correction.
            # DC_FAST rises too quickly to distinguish correction from real
            # charging, therefore its later SOC is retained only as evidence;
            # Ford Last Charge will decide the final firstSOC when available.
            if charging_type == "AC_BASIC":
                charge.start_soc = observed_soc
                charge.start_soc_source = "live_stabilized_ac"

            await self.storage.save_current_charge(charge.to_dict())

            _LOGGER.info(
                "Charging start SOC recheck: charge=%s type=%s "
                "initial=%s observed=%s selected=%s source=%s",
                charge_id,
                charging_type or "UNKNOWN",
                charge.initial_start_soc,
                observed_soc,
                charge.start_soc,
                charge.start_soc_source,
            )
        except asyncio.CancelledError:
            return
        finally:
            if self._charge_start_soc_task is task:
                self._charge_start_soc_task = None

    def _capture_live_charging_snapshot(
        self,
        charge: Charge,
        state: dict[str, Any],
        *,
        include_energy: bool = True,
    ) -> bool:
        """Retain the last valid values while charging is IN_PROGRESS."""

        charging_status = str(state.get("charging") or "").strip().upper()
        if charging_status != "IN_PROGRESS":
            return False

        changed = False

        charging_type = self._normalize_charging_type(
            state.get("charging_type")
        )
        if charging_type and charging_type != charge.charging_type:
            charge.charging_type = charging_type
            changed = True

        live_soc = optional_float(state.get("charging_soc"))
        if live_soc is None:
            live_soc = optional_float(state.get("soc"))
        if (
            live_soc is not None
            and live_soc != charge.last_live_charging_soc
        ):
            charge.last_live_charging_soc = live_soc
            changed = True

        if include_energy:
            charger_energy = optional_float(
                state.get("charger_energy_output_kwh")
            )
            if (
                charger_energy is not None
                and charger_energy >= 0
                and charger_energy != charge.charger_energy_output_kwh
            ):
                # On resume, distinguish a reset counter from a continuing one.
                # Keep the decision pending if Ford repeats the old reading.
                if charge.charging_resume_pending:
                    previous = optional_float(charge.charger_energy_output_kwh)
                    if previous is not None and charger_energy < previous - 0.05:
                        charge.charging_energy_accumulated_kwh = round(
                            charge.charging_energy_accumulated_kwh + previous, 3
                        )
                        charge.charging_resume_pending = False
                        _LOGGER.info(
                            "Ford charging counter reset: charge=%s previous=%s "
                            "new=%s accumulated=%s",
                            charge.charge_id, previous, charger_energy,
                            charge.charging_energy_accumulated_kwh,
                        )
                    elif previous is None or charger_energy > previous + 0.05:
                        charge.charging_resume_pending = False
                charge.charger_energy_output_kwh = charger_energy
                charge.energy_added_kwh_charging_status = round(
                    max(0.0, charge.charging_energy_accumulated_kwh)
                    + charger_energy,
                    2,
                )
                changed = True

        if changed:
            charge.last_live_charging_status = "IN_PROGRESS"
            charge.last_live_charging_updated_at = (
                state.get("charging_updated_at")
                or dt_util.now().isoformat()
            )
            _LOGGER.debug(
                "Charging live snapshot: charge=%s type=%s soc=%s "
                "charger_energy=%s",
                charge.charge_id,
                charge.charging_type or "UNKNOWN",
                charge.last_live_charging_soc,
                charge.charger_energy_output_kwh,
            )

        return changed

    @staticmethod
    def _capture_charging_completion_snapshot(
        charge: Charge,
        state: dict[str, Any],
    ) -> bool:
        """Capture the charging entity while it still reports COMPLETED."""

        charging_status = str(state.get("charging") or "").strip().upper()
        if charging_status != "COMPLETED":
            return False

        before = (
            charge.completion_time,
            charge.completion_soc,
            charge.charging_type,
            charge.charger_energy_output_kwh,
            charge.energy_added_kwh_charging_status,
        )

        if charge.completion_time is None:
            charge.completion_time = (
                state.get("charging_updated_at")
                or dt_util.now().isoformat()
            )

        charging_type = ChargeSessionMixin._normalize_charging_type(
            state.get("charging_type")
        )
        if charging_type:
            charge.charging_type = charging_type

        completion_soc = optional_float(state.get("charging_soc"))
        if completion_soc is None:
            completion_soc = optional_float(state.get("soc"))
        if completion_soc is None:
            completion_soc = optional_float(charge.last_live_charging_soc)
        # Until unplugging (resuming resets the value) the battery can only
        # lose energy, e.g. by preheating. The highest level is the one the
        # charge ended with; the vehicle may report it a little late.
        previous_soc = optional_float(charge.completion_soc)
        if previous_soc is not None and (
            completion_soc is None or previous_soc > completion_soc
        ):
            completion_soc = previous_soc
        charge.completion_soc = completion_soc

        charger_energy = optional_float(
            state.get("charger_energy_output_kwh")
        )
        if charger_energy is not None and charger_energy >= 0:
            charge.charger_energy_output_kwh = charger_energy
            charge.energy_added_kwh_charging_status = round(
                max(0.0, charge.charging_energy_accumulated_kwh)
                + charger_energy,
                2,
            )

        after = (
            charge.completion_time,
            charge.completion_soc,
            charge.charging_type,
            charge.charger_energy_output_kwh,
            charge.energy_added_kwh_charging_status,
        )
        return after != before

    def _update_charge_energy_values(self, charge: Charge) -> None:
        """Reconcile vehicle-energy sources without discarding provenance."""

        start_soc = optional_float(charge.start_soc)
        end_soc = optional_float(charge.end_soc)
        energy_calculated = None
        if start_soc is not None and end_soc is not None:
            energy_calculated = round(
                (max(0.0, end_soc - start_soc) / 100)
                * self.battery_capacity,
                2,
            )

        energy_fordpass = None
        snapshot = charge.fordpass_last_charge
        if isinstance(snapshot, dict):
            raw_energy = self._snapshot_attribute(snapshot, "energyConsumed")
            try:
                if raw_energy is not None:
                    energy_fordpass = round(float(raw_energy), 2)
            except (TypeError, ValueError):
                _LOGGER.debug(
                    "FordPass energyConsumed is not numeric: %r",
                    raw_energy,
                )

        energy_charging_status = optional_float(
            charge.energy_added_kwh_charging_status
        )
        if energy_charging_status is None:
            energy_charging_status = optional_float(
                charge.charger_energy_output_kwh
            )
        if energy_charging_status is not None:
            energy_charging_status = round(energy_charging_status, 2)

        charge.energy_added_kwh_calculated = energy_calculated
        charge.energy_added_kwh_fordpass = energy_fordpass
        charge.energy_added_kwh_charging_status = energy_charging_status

        # Primary *vehicle* energy. Billed/metered energy stays separate and is
        # already preferred by the cost calculator, which also allows charging
        # losses to be derived from billed minus vehicle energy. Vehicle values
        # that clearly disagree with the SOC increase are not used (#113).
        soc_delta = (
            end_soc - start_soc
            if start_soc is not None and end_soc is not None
            else None
        )
        energy_curve = (
            self._charge_power_energy_kwh(charge)
            if hasattr(self, "_charge_power_energy_kwh")
            else None
        )
        # The Ford charging counter can stay far too low across a pause or a
        # counter reset; the power curve then is the better vehicle value.
        if energy_curve is not None and (
            energy_charging_status is None
            or energy_charging_status < energy_curve * CURVE_PREFERRED_BELOW_RATIO
        ):
            ordered = (
                ("ford_last_charge", energy_fordpass),
                ("power_curve", energy_curve),
                ("charging_status", energy_charging_status),
            )
        else:
            ordered = (
                ("ford_last_charge", energy_fordpass),
                ("charging_status", energy_charging_status),
                ("power_curve", energy_curve),
            )
        for source, value in ordered:
            if value is None or value <= 0:
                continue
            if plausible_vehicle_energy(value, energy_calculated, soc_delta):
                charge.energy_added_kwh = value
                charge.energy_source = source
                return
            _LOGGER.warning(
                "Ignoring implausible %s energy for charge %s: %.2f kWh "
                "for SOC %s -> %s %% (SOC-based %.2f kWh)",
                source, charge.charge_id, value, start_soc, end_soc,
                energy_calculated,
            )
        charge.energy_added_kwh = energy_calculated
        charge.energy_source = "soc_calculated"

    async def _async_correct_charge_position(self) -> None:
        """Charge where the last trip ended when the vehicle position is a phone.

        The phone used as vehicle position may have stayed at home while the
        other person drove. The trip end is then taken from the phone that
        travelled; with an unchanged odometer the vehicle charges there.
        """
        charge, trip = self.current_charge, self.last_completed_trip
        if charge is None or trip is None or not self._vehicle_tracker_is_route_phone():
            return
        if not self._same_odometer(
            {"odometer": trip.end_odometer}, self._read_vehicle_state()
        ):
            return
        started = dt_util.parse_datetime(str(charge.start_time or ""))
        trip_started = dt_util.parse_datetime(str(trip.start_time or ""))
        if started is None or trip_started is None or started < trip_started:
            return
        position = {"latitude": trip.end_latitude, "longitude": trip.end_longitude}
        if not self._moved_apart(
            {"latitude": charge.start_latitude, "longitude": charge.start_longitude},
            position,
        ):
            return
        charge.start_latitude = trip.end_latitude
        charge.start_longitude = trip.end_longitude
        charge.start_address = trip.end_address
        for name in ("id", "name", "brand", "operator", "network", "quality",
                     "type", "distance_m"):
            setattr(charge, f"charging_site_{name}", None)
        for name in ("power_kw", "capacity", "connectors"):
            setattr(charge, f"charging_site_{name}", [])
        if not await self.charging_location_resolver.async_apply_user_location(charge):
            self._apply_charging_site(await self._get_charging_site(position))
        await self.storage.save_current_charge(charge.to_dict())
        _LOGGER.info(
            "Charging position of %s corrected to the end of trip %s",
            charge.charge_id, trip.trip_id,
        )

    async def start_charge(self):
        """Start charging session."""

        async with self._charge_lock:
            # A recovered current_charge must never block a new real charging
            # edge when that exact charge already exists in the archive.
            if (
                self.current_charge is not None
                and await self._charge_id_is_archived(
                    self.current_charge.charge_id
                )
            ):
                stale_charge_id = self.current_charge.charge_id
                self._stop_waiting_for_last_charge()
                await self.storage.delete_current_charge()
                self.current_charge = None
                _LOGGER.warning(
                    "Discarded stale archived current charge %s before "
                    "starting a new charging session",
                    stale_charge_id,
                )

            # A new IN_PROGRESS event permanently closes a previous session
            # that was still waiting for delayed FordPass data.
            if self.waiting_for_last_charge and self.current_charge:
                previous_charge_id = self.current_charge.charge_id
                self._stop_waiting_for_last_charge()
                self.current_charge.fordpass_pending = False

                await self._finalize_charge(
                    self._read_vehicle_state()
                )

                _LOGGER.info(
                    "Previous charging session %s finalized because a new "
                    "charging session started",
                    previous_charge_id,
                )

            if self.current_charge:
                return

            state = self._read_vehicle_state()
            address = await self._get_address(state)

            self.current_charge = Charge()
            self.current_charge.last_charge_baseline_signature = (
                self.last_charge_signature
            )

            self.current_charge.start(
                soc=state.get("soc"),
                latitude=state.get("latitude"),
                longitude=state.get("longitude"),
                address=address,
            )
            self.current_charge.charging_type = self._normalize_charging_type(
                state.get("charging_type")
            )
            self._capture_live_charging_snapshot(
                self.current_charge,
                state,
                include_energy=False,
            )

            # A user-defined charging location is authoritative and must win
            # over the bundled/generated OSM database.  Resolve it first at
            # charge start; only fall back to OSM when no user site matches.
            user_site_applied = (
                await self.charging_location_resolver.async_apply_user_location(
                    self.current_charge
                )
            )
            if not user_site_applied:
                charging_site = await self._get_charging_site(state)
                self._apply_charging_site(charging_site)

            if self.trip_pause_data is None and self.current_trip is None:
                await self._async_correct_charge_position()
            await self._try_link_charge_to_trip({
                **state,
                "latitude": self.current_charge.start_latitude,
                "longitude": self.current_charge.start_longitude,
            })
            self._begin_external_meter(self.current_charge)
            self._begin_dynamic_price(self.current_charge)

            await self.storage.save_current_charge(
                self.current_charge.to_dict()
            )

            _LOGGER.info(
                "Charging started at %s%% (type=%s)",
                state.get("soc"),
                self.current_charge.charging_type or "UNKNOWN",
            )

            self._schedule_charge_start_soc_recheck(
                self.current_charge.charge_id
            )
            # The power sensor may already report before charging starts.
            if self.charge_power_entity:
                self._record_charge_power(
                    self.hass.states.get(self.charge_power_entity)
                )
            self._schedule_coordinator_update(state)

    async def finish_charge(self):
        """Finish charging locally and wait for stable FordPass data."""

        async with self._charge_lock:
            if not self.current_charge:
                return

            if self.waiting_for_last_charge:
                return

            charge = self.current_charge
            if charge.pause_started_at is not None:
                started = self._parse_fordpass_datetime(charge.pause_started_at)
                if started is not None:
                    charge.pause_duration_seconds += max(
                        0.0, (dt_util.now() - started).total_seconds()
                    )
                charge.pause_started_at = None
            self._cancel_charge_start_soc_recheck()

            # Capture COMPLETED immediately. Ford may switch the same entity to
            # NOT_PLUGGED_IN/UNKNOWN before the normal stable-state wait ends.
            completion_state = self._read_vehicle_state()
            self._capture_charging_completion_snapshot(
                charge,
                completion_state,
            )
            # Freeze the HA grid meter when the charger actually finishes,
            # not when delayed FordPass Last Charge is finally archived.
            self._finish_external_meter(charge)
            self._finish_dynamic_price(charge)

            state = await self._wait_for_stable_vehicle_state()
            # Ford can publish ChargerEnergyOutput a few seconds after the
            # first COMPLETED edge. Refresh the snapshot once more while
            # preserving the timestamp of the first completion event.
            self._capture_charging_completion_snapshot(charge, state)
            _LOGGER.info(
                "Charge end: soc=%s charging=%s type=%s "
                "charger_energy=%s lat=%s lon=%s",
                state.get("soc"),
                state.get("charging"),
                charge.charging_type,
                charge.charger_energy_output_kwh,
                state.get("latitude"),
                state.get("longitude"),
            )

            if self.current_charge is not charge:
                _LOGGER.debug(
                    "Charging session changed while finishing; "
                    "aborting stale handler"
                )
                return

            address = None
            if (
                self._vehicle_tracker_is_route_phone()
                and charge.start_latitude is not None
                and charge.start_longitude is not None
            ):
                # The vehicle does not move while charging; the phone does.
                state = {
                    **state,
                    "latitude": charge.start_latitude,
                    "longitude": charge.start_longitude,
                }
                address = charge.start_address
            if address is None:
                address = await self._get_address(state)

            end_soc = charge.completion_soc
            if end_soc is None:
                end_soc = optional_float(state.get("charging_soc"))
            if end_soc is None:
                end_soc = optional_float(state.get("soc"))
            if end_soc is None:
                end_soc = optional_float(charge.last_live_charging_soc)
            peak_soc = optional_float(charge.session_peak_soc)
            peak_kept = peak_soc is not None and (
                end_soc is None or peak_soc > end_soc
            )
            if peak_kept:
                end_soc = peak_soc

            charge.finish(
                soc=end_soc,
                latitude=state.get("latitude"),
                longitude=state.get("longitude"),
                address=address,
            )
            # With a physical plug-status sensor, COMPLETED marks the end
            # of energy transfer, not the end of the charging session.
            # Charge.finish() just captured the real unplug event. Keep that
            # timestamp for session chronology and Ford Last Charge pairing.
            # Non-plug-aware sources retain their established COMPLETED end.
            if charge.completion_time is not None and not self.plug_entity:
                charge.end_time = charge.completion_time
                charge.detected_end_time = charge.completion_time
            if charge.completion_soc is not None or peak_kept:
                charge.end_soc_source = "charging_completed"

            # Retry charging-site detection at the end of the session if the
            # start coordinates did not produce a match.
            if not charge.charging_site_id:
                charging_site = await self._get_charging_site(state)
                self._apply_charging_site(charging_site)

            if self.last_charge_entity:
                charge.fordpass_pending = True
                charge.data_source = "local"

                await self.storage.save_current_charge(
                    charge.to_dict()
                )

                self._start_waiting_for_last_charge()

                _LOGGER.info(
                    "Charging completed; waiting for stable FordPass "
                    "Last Charge data"
                )
                return

            await self._finalize_charge(state)

    async def _apply_home_charging_costs(
        self,
        charge: Charge,
    ) -> bool:
        """Apply central automatic charging-cost calculation."""

        return self.charging_cost_calculator.recalculate(
            charge,
            allow_automatic_tariff=True,
        )

    async def _finalize_charge(self, state):
        """Finalize and save charging session exactly once."""

        if self.current_charge is None:
            return

        if self._charge_finalizing:
            _LOGGER.debug(
                "Charging finalization already in progress; duplicate request ignored"
            )
            return

        self._charge_finalizing = True
        charge_obj = self.current_charge

        try:
            # Once a matching Last Charge dataset is available, use its
            # precise begin/end timestamps before archiving.  This avoids a
            # false Journey overlap when the next trip starts immediately
            # after unplugging while the local finish handler is still waiting
            # for a stable vehicle state.
            if isinstance(charge_obj.fordpass_last_charge, dict):
                self._apply_fordpass_snapshot_session_values(
                    charge_obj,
                    charge_obj.fordpass_last_charge,
                )

            charge_obj = await self.charging_location_resolver.async_resolve(
                charge_obj
            )
            self._update_charge_energy_values(charge_obj)
            self._finish_external_meter(charge_obj)
            self._finish_dynamic_price(charge_obj)
            self._apply_external_meter_energy(charge_obj)

            _LOGGER.info(
                "Charging energy reconciled: charge=%s source=%s "
                "primary=%s ford_last_charge=%s charging_status=%s "
                "soc_calculated=%s billed=%s",
                charge_obj.charge_id,
                charge_obj.energy_source,
                charge_obj.energy_added_kwh,
                charge_obj.energy_added_kwh_fordpass,
                charge_obj.energy_added_kwh_charging_status,
                charge_obj.energy_added_kwh_calculated,
                charge_obj.energy_billed_kwh,
            )

            await self._apply_home_charging_costs(charge_obj)
            self._apply_dynamic_meter_costs(charge_obj)
            charge_obj.finalize_costs()
            charge = charge_obj.to_dict()

            archive_saved = await self.storage.save_charge(charge)
            cache_saved = await self.storage.save_last_charge(charge)

            if not archive_saved or not cache_saved:
                _LOGGER.error(
                    "Charging session %s could not be saved completely; "
                    "recovery data retained",
                    charge.get("charge_id"),
                )
                return

            await self._async_complete_charge_power_curve(charge_obj)

            await self.history.refresh_statistics()

            # Keep the daily Journey archive synchronized with completed
            # charging sessions, including late FordPass Last Charge recovery.
            # This mirrors the existing automatic Journey rebuild after a trip.
            if self.journey_rebuilder is not None:
                try:
                    start_time = dt_util.parse_datetime(
                        str(charge.get("start_time") or "")
                    )

                    if start_time is None:
                        raise ValueError(
                            "Saved charge has no valid start_time"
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
                        "Journey rebuilt automatically for %s after charge %s",
                        journey_date,
                        charge.get("charge_id"),
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.exception(
                        "Automatic Journey rebuild failed after charge %s",
                        charge.get("charge_id"),
                    )

            if self.current_charge is charge_obj:
                self._unsubscribe_external_meter()
                self._unsubscribe_dynamic_price()
                await self.storage.delete_current_charge()
                self.current_charge = None

            self._schedule_coordinator_update(state)

            _LOGGER.info("Charging session saved successfully")

        finally:
            self._charge_finalizing = False
