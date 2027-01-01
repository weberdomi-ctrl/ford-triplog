"""FordPass last-charge snapshots: waiting, matching and repairing archived charges.

Mixin for FordTriplogCoordinator. Moved unchanged from coordinator.py
(2.9.0 coordinator split); methods use the coordinator's state via self.
"""
from __future__ import annotations

import logging
import json
from datetime import datetime, timedelta
from typing import Any
from homeassistant.core import State
from homeassistant.util import dt as dt_util
from .charge import Charge
from .utils import optional_float

# Log under the coordinator logger so log output stays unchanged.
_LOGGER = logging.getLogger(f"{__package__}.coordinator")

LATE_LAST_CHARGE_END_TOLERANCE_SECONDS = 900
LATE_LAST_CHARGE_MAX_START_DELAY_SECONDS = 6 * 3600
LATE_LAST_CHARGE_MAX_AGE_SECONDS = 7 * 24 * 3600
LATE_LAST_CHARGE_SOC_TOLERANCE = 5.0
# After charging, a vehicle that stays plugged in can lose energy (preheating).
PLUGGED_IN_AFTER_CHARGE_SECONDS = 300
MAX_PLUGGED_IN_SOC_LOSS = 20.0
LATE_LAST_CHARGE_LOCATION_TOLERANCE_METERS = 1000.0


class LastChargeMixin:
    """FordPass last-charge snapshots: waiting, matching and repairing archived charges."""

    @staticmethod
    def _last_charge_to_snapshot(
        state: State | None,
    ) -> dict[str, Any] | None:
        """Return the complete Last Charge dataset."""

        if state is None:
            return None

        return {
            "state": state.state,
            "attributes": dict(state.attributes),
        }

    @classmethod
    def _last_charge_to_signature(
        cls,
        state: State | None,
    ) -> str:
        """Return a stable comparison value for state and all attributes."""

        snapshot = cls._last_charge_to_snapshot(state)

        return json.dumps(
            snapshot,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )

    def _handle_last_charge_state_change(
        self,
        new_state: State | None,
    ) -> None:
        """Observe changes of the complete configured Last Charge entity."""

        new_signature = self._last_charge_to_signature(new_state)

        if new_signature == self.last_charge_signature:
            return

        previous_snapshot = self.last_charge_snapshot
        self.last_charge_snapshot = self._last_charge_to_snapshot(new_state)
        self.last_charge_signature = new_signature

        _LOGGER.debug(
            "Last Charge dataset changed: previous=%s current=%s",
            previous_snapshot,
            self.last_charge_snapshot,
        )

        if not self.waiting_for_last_charge:
            # FordPass commonly restores/publishes its Last Charge entity a few
            # seconds after Ford Triplog has completed async_setup(). Build
            # 23031 only reconciled once during startup, so a recent missing
            # charge could still be skipped if the fresh ChargeData arrived
            # afterwards. Re-run the guarded reconciliation for this late
            # dataset. The archive/time/active-charging checks inside the
            # reconcile method keep this idempotent and safe.
            if (
                self.current_charge is None
                and self.last_charge_snapshot is not None
            ):
                self.hass.async_create_task(
                    self._async_reconcile_late_last_charge()
                )
            return

        if self.current_charge is None:
            return

        if (
            new_signature
            == self.current_charge.last_charge_baseline_signature
        ):
            return

        self._restart_last_charge_timer()

    async def _async_reconcile_late_last_charge(self) -> None:
        """Backfill a recent Last Charge that arrived after integration setup."""

        async with self._charge_lock:
            if self.waiting_for_last_charge or self.current_charge is not None:
                return

            _LOGGER.debug(
                "Late FordPass Last Charge update received; "
                "checking for matching archived charging session"
            )
            await self._async_reconcile_last_charge_archive()

    def _start_waiting_for_last_charge(
        self,
        timeout_seconds: float | None = None,
    ) -> None:
        """Wait for a new matching FordPass dataset with a hard timeout."""

        self.waiting_for_last_charge = True
        self._cancel_last_charge_timer()
        self._cancel_last_charge_timeout_timer()

        timeout = (
            float(self.last_charge_match_timeout)
            if timeout_seconds is None
            else max(0.0, float(timeout_seconds))
        )

        self.last_charge_timeout_timer = self.hass.loop.call_later(
            timeout,
            self._last_charge_match_timed_out,
        )

        # A dataset that was already present when charging started is stale.
        # Only start stabilization if FordPass has produced a new signature.
        if (
            self.current_charge is not None
            and self.last_charge_signature
            != self.current_charge.last_charge_baseline_signature
        ):
            self._restart_last_charge_timer()

        _LOGGER.info(
            "Waiting up to %.0fs for a new matching FordPass Last Charge dataset",
            timeout,
        )

    def _resume_pending_charge_from_recovery(self) -> None:
        """Resume or immediately expire a pending recovered charge."""

        charge = self.current_charge
        if charge is None or not charge.end_time:
            return

        end_time = self._parse_fordpass_datetime(charge.end_time)
        if end_time is None:
            _LOGGER.warning(
                "Recovered charge %s has an invalid end time; finalizing locally",
                charge.charge_id,
            )
            self.waiting_for_last_charge = True
            self.hass.async_create_task(
                self._async_last_charge_match_timed_out()
            )
            return

        now = dt_util.now()
        elapsed = max(0.0, (now - end_time).total_seconds())
        remaining = max(
            0.0,
            float(self.last_charge_match_timeout) - elapsed,
        )

        _LOGGER.info(
            "Recovered pending charge %s: %.0fs elapsed, %.0fs timeout remaining",
            charge.charge_id,
            elapsed,
            remaining,
        )

        self._start_waiting_for_last_charge(remaining)

    def _stop_waiting_for_last_charge(self) -> None:
        """Stop Last Charge matching and cancel all associated timers."""

        self.waiting_for_last_charge = False
        self._cancel_last_charge_timer()
        self._cancel_last_charge_timeout_timer()

        _LOGGER.debug("Stopped waiting for Last Charge dataset")

    def _restart_last_charge_timer(self) -> None:
        """Restart the Last Charge stabilization timer."""

        self._cancel_last_charge_timer()

        self.last_charge_timer = self.hass.loop.call_later(
            self.last_charge_stable_time,
            self._last_charge_stabilized,
        )

        _LOGGER.debug(
            "Last Charge stabilization timer started for %ss",
            self.last_charge_stable_time,
        )

    def _cancel_last_charge_timer(self) -> None:
        """Cancel the Last Charge stabilization timer if active."""

        if self.last_charge_timer is None:
            return

        self.last_charge_timer.cancel()
        self.last_charge_timer = None

        _LOGGER.debug("Last Charge stabilization timer cancelled")

    def _cancel_last_charge_timeout_timer(self) -> None:
        """Cancel the overall FordPass matching timeout."""

        if self.last_charge_timeout_timer is None:
            return

        self.last_charge_timeout_timer.cancel()
        self.last_charge_timeout_timer = None

    def _last_charge_stabilized(self) -> None:
        """Schedule validation after the Last Charge dataset is stable."""

        self.last_charge_timer = None

        _LOGGER.debug(
            "Last Charge dataset stable for %ss",
            self.last_charge_stable_time,
        )

        self.hass.async_create_task(
            self._async_last_charge_stabilized()
        )

    def _last_charge_match_timed_out(self) -> None:
        """Schedule local finalization after the overall timeout."""

        self.last_charge_timeout_timer = None
        self.hass.async_create_task(
            self._async_last_charge_match_timed_out()
        )

    @staticmethod
    def _snapshot_attribute(
        snapshot: dict[str, Any] | None,
        *path: str,
    ) -> Any:
        """Read a nested attribute from a Last Charge snapshot."""

        value: Any = (
            snapshot.get("attributes", {})
            if snapshot is not None
            else {}
        )

        for key in path:
            if not isinstance(value, dict):
                return None
            value = value.get(key)

        return value

    @staticmethod
    def _parse_fordpass_datetime(value: Any) -> datetime | None:
        """Return a timezone-aware datetime from a local or FordPass value."""

        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str) and value:
            parsed = dt_util.parse_datetime(value)
        else:
            return None

        if parsed is None:
            return None

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_util.UTC)

        return parsed

    async def _charge_id_is_archived(self, charge_id: Any) -> bool:
        """Return whether a charge ID already exists in the SQLite archive."""

        normalized = str(charge_id or "").strip()
        if not normalized:
            return False

        archived = await self.storage.load_archived_charges()
        return any(
            str(item.get("charge_id") or "").strip() == normalized
            for item in archived
            if isinstance(item, dict)
        )

    @classmethod
    def _fordpass_snapshot_times(
        cls,
        snapshot: dict[str, Any] | None,
        *,
        reference_end: datetime | None = None,
    ) -> tuple[datetime | None, datetime | None]:
        """Return robust FordPass charge begin/end timestamps.

        Some Ford Last Charge datasets keep ``energyTransferDuration.end`` at a
        much later timestamp while ``totalTime`` still contains the real energy
        transfer duration.  This happens, for example, when the vehicle remains
        plugged in for hours after charging has completed.  Treating that stale
        end timestamp as authoritative can make a locally archived session look
        unrelated and trigger a duplicate late-recovery charge.

        When a local reference end is available, choose the Ford end candidate
        closest to that completed charge.  Without a local reference, prefer the
        duration-derived end if the explicit transfer end disagrees with it by
        more than 15 minutes.
        """

        if not isinstance(snapshot, dict):
            return None, None

        transfer_begin = cls._parse_fordpass_datetime(
            cls._snapshot_attribute(
                snapshot,
                "energyTransferDuration",
                "begin",
            )
        )
        plug_in = cls._parse_fordpass_datetime(
            cls._snapshot_attribute(
                snapshot,
                "plugDetails",
                "plugInTime",
            )
        )
        ford_start = transfer_begin or plug_in

        transfer_end = cls._parse_fordpass_datetime(
            cls._snapshot_attribute(
                snapshot,
                "energyTransferDuration",
                "end",
            )
        )
        plug_out = cls._parse_fordpass_datetime(
            cls._snapshot_attribute(
                snapshot,
                "plugDetails",
                "plugOutTime",
            )
        )
        timestamp = cls._parse_fordpass_datetime(
            cls._snapshot_attribute(snapshot, "timeStamp")
        )

        derived_end: datetime | None = None
        total_time = optional_float(
            cls._snapshot_attribute(
                snapshot,
                "energyTransferDuration",
                "totalTime",
            )
        )
        if (
            transfer_begin is not None
            and total_time is not None
            and 0 < total_time <= 7 * 24 * 3600
        ):
            derived_end = transfer_begin + timedelta(seconds=total_time)

        transfer_candidates = [
            candidate
            for candidate in (transfer_end, derived_end)
            if candidate is not None
        ]

        if reference_end is not None and transfer_candidates:
            ford_end = min(
                transfer_candidates,
                key=lambda candidate: abs(
                    (candidate - reference_end).total_seconds()
                ),
            )
        elif transfer_end is not None and derived_end is not None:
            drift_seconds = abs(
                (transfer_end - derived_end).total_seconds()
            )
            ford_end = (
                derived_end
                if drift_seconds > 900
                else transfer_end
            )
        else:
            ford_end = transfer_end or derived_end

        # Only fall back to plug-out/publication timestamps when Ford supplied
        # no usable energy-transfer end information at all.  Plug-out can be
        # many hours after the actual charging completion.
        if ford_end is None:
            ford_end = plug_out or timestamp

        return ford_start, ford_end

    @classmethod
    def _local_charge_end_candidates(
        cls,
        end_time: Any,
        completion_time: Any,
    ) -> list[datetime]:
        """Local times a FordPass energy-transfer end may correspond to.

        When the plug stays connected after charging completed, ``end_time``
        is the plug-out time while ``completion_time`` is when the energy
        transfer ended. FordPass reports the transfer end, so both are
        candidates.
        """

        candidates: list[datetime] = []
        for value in (completion_time, end_time):
            parsed = cls._parse_fordpass_datetime(value)
            if parsed is not None and parsed not in candidates:
                candidates.append(parsed)
        return candidates

    @classmethod
    def _closest_fordpass_end(
        cls,
        snapshot: dict[str, Any] | None,
        local_ends: list[datetime],
    ) -> tuple[datetime | None, datetime, datetime, float] | None:
        """Return ``(ford_start, ford_end, local_end, drift_seconds)``.

        Picks the local end candidate closest to the FordPass end.
        """

        best: tuple[datetime | None, datetime, datetime, float] | None = None
        for local_end in local_ends:
            ford_start, ford_end = cls._fordpass_snapshot_times(
                snapshot,
                reference_end=local_end,
            )
            if ford_end is None:
                continue
            drift = abs((local_end - ford_end).total_seconds())
            if best is None or drift < best[3]:
                best = (ford_start, ford_end, local_end, drift)
        return best

    @classmethod
    def _archived_charge_represents_snapshot(
        cls,
        charge: dict[str, Any],
        snapshot: dict[str, Any],
    ) -> bool:
        """Return whether an archived charge already represents FordPass data."""

        local_start = cls._parse_fordpass_datetime(charge.get("start_time"))
        closest = cls._closest_fordpass_end(
            snapshot,
            cls._local_charge_end_candidates(
                charge.get("end_time"),
                charge.get("completion_time"),
            ),
        )
        local_end: datetime | None
        end_drift: float | None
        if closest is not None:
            ford_start, ford_end, local_end, end_drift = closest
        else:
            ford_start, ford_end = cls._fordpass_snapshot_times(snapshot)
            local_end = None
            end_drift = None
        if ford_end is None:
            return False

        embedded = charge.get("fordpass_last_charge")
        if isinstance(embedded, dict):
            embedded_start, embedded_end = cls._fordpass_snapshot_times(
                embedded
            )
            if (
                embedded_end is not None
                and abs((embedded_end - ford_end).total_seconds()) <= 60
                and (
                    ford_start is None
                    or embedded_start is None
                    or abs(
                        (embedded_start - ford_start).total_seconds()
                    ) <= 60
                )
            ):
                return True

        if local_end is None or end_drift is None:
            return False

        end_matches = end_drift <= 900
        if ford_start is None or local_start is None:
            return end_matches

        return (
            end_matches
            and abs((local_start - ford_start).total_seconds()) <= 900
        )

    @classmethod
    def _unplugged_after_completion(cls, completion_time: Any, end_time: Any) -> bool:
        """Whether the vehicle stayed plugged in for a while after charging."""
        completion = cls._parse_fordpass_datetime(completion_time)
        end = cls._parse_fordpass_datetime(end_time)
        if completion is None or end is None:
            return False
        return (end - completion).total_seconds() >= PLUGGED_IN_AFTER_CHARGE_SECONDS

    @classmethod
    def _end_soc_drift(cls, item: dict[str, Any], ford_last_soc: float) -> float | None:
        """Difference between a stored end SOC and FordPass' SOC at unplugging.

        A lower FordPass value is expected when the vehicle stayed plugged in
        after charging, so it does not count against the same session.
        """
        local = optional_float(item.get("end_soc"))
        if local is None:
            return None
        if 0 < local - ford_last_soc <= MAX_PLUGGED_IN_SOC_LOSS and (
            optional_float(item.get("session_peak_soc")) == local
            or cls._unplugged_after_completion(
                item.get("completion_time"), item.get("end_time")
            )
        ):
            return 0.0
        return abs(ford_last_soc - local)

    @classmethod
    def _apply_fordpass_snapshot_session_values(
        cls,
        charge: Charge,
        snapshot: dict[str, Any] | None,
        *,
        allow_start_drift: bool = False,
        archived: bool = False,
    ) -> bool:
        """Apply canonical FordPass session timestamps and SOC values.

        The local charging state is intentionally used to detect the session
        quickly.  FordPass Last Charge, however, contains the vehicle's final
        plug/energy-transfer timestamps and is therefore the better source for
        Journey chronology once a matching dataset is available.
        """

        if not isinstance(snapshot, dict):
            return False

        local_start = cls._parse_fordpass_datetime(charge.start_time)
        local_end = cls._parse_fordpass_datetime(charge.end_time)
        ford_start, ford_end = cls._fordpass_snapshot_times(
            snapshot,
            reference_end=local_end,
        )
        if ford_start is None or ford_end is None or ford_end < ford_start:
            return False

        # The charge ID is created from the locally detected start.  Require
        # the precise Ford start to remain close to it before trusting the
        # embedded dataset.  The end may be much further away because earlier
        # builds could keep a stale charge open for hours/days.
        if (
            not allow_start_drift
            and
            local_start is not None
            and abs((local_start - ford_start).total_seconds()) > 900
        ):
            return False

        changed = False
        canonical_start = dt_util.as_local(ford_start).isoformat()
        canonical_end = dt_util.as_local(ford_end).isoformat()

        if charge.start_time != canonical_start:
            charge.start_time = canonical_start
            changed = True

        if charge.end_time != canonical_end:
            charge.end_time = canonical_end
            changed = True

        first_soc = optional_float(
            cls._snapshot_attribute(snapshot, "stateOfCharge", "firstSOC")
        )
        last_soc = optional_float(
            cls._snapshot_attribute(snapshot, "stateOfCharge", "lastSOC")
        )

        if first_soc is not None:
            charge.fordpass_start_soc = first_soc
            if charge.start_soc != first_soc:
                charge.start_soc = first_soc
                changed = True
            charge.start_soc_source = "ford_last_charge"

        if last_soc is not None:
            charge.fordpass_end_soc = last_soc
            end_soc, source = last_soc, "ford_last_charge"
            completion_soc = optional_float(charge.completion_soc)
            peak_soc = optional_float(charge.session_peak_soc)
            peak_kept = peak_soc is not None and peak_soc > last_soc
            if peak_kept:
                completion_soc = max(peak_soc, completion_soc or 0.0)
            # FordPass reports the level at unplugging. When the vehicle stayed
            # plugged in and lost energy (preheating), the charge ended higher.
            # Archived charges keep the choice made when they were saved.
            if (
                completion_soc is not None
                and completion_soc > last_soc
                and (
                    peak_kept
                    or cls._unplugged_after_completion(
                        charge.completion_time, charge.end_time
                    )
                )
                and (not archived or charge.end_soc_source == "charging_completed")
            ):
                end_soc, source = completion_soc, "charging_completed"
            if charge.end_soc != end_soc:
                charge.end_soc = end_soc
                changed = True
            charge.end_soc_source = source

        ford_charging_type = cls._normalize_charging_type(
            cls._snapshot_attribute(snapshot, "chargerType")
        )
        if ford_charging_type is not None:
            charge.charging_type = ford_charging_type

        if changed:
            _LOGGER.info(
                "Applied canonical Last Charge session values: charge=%s "
                "start=%s end=%s local_end_before=%s",
                charge.charge_id,
                canonical_start,
                canonical_end,
                local_end.isoformat() if local_end is not None else None,
            )

        return changed

    @classmethod
    def _charge_from_fordpass_snapshot(
        cls,
        snapshot: dict[str, Any],
    ) -> Charge | None:
        """Build a completed Charge from one FordPass Last Charge dataset."""

        ford_start, ford_end = cls._fordpass_snapshot_times(snapshot)
        if ford_start is None or ford_end is None:
            return None

        attributes = snapshot.get("attributes")
        if not isinstance(attributes, dict):
            return None

        local_start = dt_util.as_local(ford_start)
        local_end = dt_util.as_local(ford_end)

        charge = Charge()
        charge.charge_id = local_start.strftime("%Y%m%dT%H%M%S")
        charge.created = local_start.isoformat()
        charge.start_time = local_start.isoformat()
        charge.end_time = local_end.isoformat()
        charge.start_soc = optional_float(
            cls._snapshot_attribute(snapshot, "stateOfCharge", "firstSOC")
        )
        charge.end_soc = optional_float(
            cls._snapshot_attribute(snapshot, "stateOfCharge", "lastSOC")
        )

        location = attributes.get("location")
        if isinstance(location, dict):
            latitude = optional_float(location.get("latitude"))
            longitude = optional_float(location.get("longitude"))
            charge.start_latitude = latitude
            charge.start_longitude = longitude
            charge.end_latitude = latitude
            charge.end_longitude = longitude

            raw_address = location.get("address")
            if isinstance(raw_address, dict):
                address_1 = str(raw_address.get("address1") or "").strip()
                postcode = str(raw_address.get("postalCode") or "").strip()
                city = str(raw_address.get("city") or "").strip()
                state = str(raw_address.get("state") or "").strip()
                country = str(raw_address.get("country") or "").strip()
                display = ", ".join(
                    part
                    for part in (
                        address_1,
                        " ".join(part for part in (postcode, city) if part),
                        state,
                        country,
                    )
                    if part
                )
                normalized_address = {
                    "display": display or None,
                    "road": address_1 or None,
                    "house_number": None,
                    "postcode": postcode or None,
                    "city": city or None,
                    "state": state or None,
                    "country": country or None,
                    "latitude": latitude,
                    "longitude": longitude,
                    "source": "fordpass",
                }
                charge.start_address = dict(normalized_address)
                charge.end_address = dict(normalized_address)

        charge.fordpass_last_charge = dict(snapshot)
        charge.fordpass_pending = False
        charge.data_source = "fordpass"
        return charge

    async def _async_repair_archived_charge_from_snapshot(
        self,
        data: dict[str, Any],
    ) -> bool:
        """Repair archived charge timing from its embedded Last Charge.

        A matching Last Charge snapshot is authoritative for the real charging
        begin/end timestamps.  Even a drift of only a few seconds matters for
        Journey chronology when the next trip starts immediately after unplug.
        """

        snapshot = data.get("fordpass_last_charge")
        if not isinstance(snapshot, dict):
            return False

        local_start = self._parse_fordpass_datetime(data.get("start_time"))
        local_end = self._parse_fordpass_datetime(data.get("end_time"))
        ford_start, ford_end = self._fordpass_snapshot_times(
            snapshot,
            reference_end=local_end,
        )

        if ford_start is None or ford_end is None or local_start is None:
            return False

        # Embedded Last Charge is only trusted when the local session start
        # identifies the same charging event.
        if abs((local_start - ford_start).total_seconds()) > 900:
            return False

        original_end_drift = (
            abs((local_end - ford_end).total_seconds())
            if local_end is not None
            else None
        )

        charge = Charge.from_dict(data)
        if not self._apply_fordpass_snapshot_session_values(
            charge, snapshot, archived=True
        ):
            return False

        # If an old build captured the end location far after the actual charge
        # ended, repair location/site as well.  Small timestamp races keep the
        # already resolved charging-site metadata untouched.
        if original_end_drift is not None and original_end_drift > 3600:
            attributes = snapshot.get("attributes")
            location = (
                attributes.get("location")
                if isinstance(attributes, dict)
                else None
            )
            if isinstance(location, dict):
                latitude = optional_float(location.get("latitude"))
                longitude = optional_float(location.get("longitude"))
                if latitude is not None and longitude is not None:
                    charge.end_latitude = latitude
                    charge.end_longitude = longitude
                    if (
                        charge.start_latitude is None
                        or charge.start_longitude is None
                    ):
                        charge.start_latitude = latitude
                        charge.start_longitude = longitude
                    if charge.start_address is not None:
                        charge.end_address = charge.start_address

            charge.charging_site_id = None
            charge.charging_site_name = None
            charge.charging_site_brand = None
            charge.charging_site_operator = None
            charge.charging_site_network = None
            charge.charging_site_power_kw = []
            charge.charging_site_capacity = []
            charge.charging_site_connectors = []
            charge.charging_site_quality = None
            charge.charging_site_distance_m = None
            charge = await self.charging_location_resolver.async_resolve(charge)

        self._update_charge_energy_values(charge)
        await self._apply_home_charging_costs(charge)

        repaired_data = charge.to_dict()
        saved = await self.storage.save_charge(repaired_data)
        if saved:
            cached_last = await self.storage.load_last_charge()
            if (
                isinstance(cached_last, dict)
                and str(cached_last.get("charge_id") or "").strip()
                == str(charge.charge_id or "").strip()
            ):
                await self.storage.save_last_charge(repaired_data)

            _LOGGER.warning(
                "Repaired archived charging session %s from embedded "
                "Last Charge timestamps (end drift=%ss)",
                charge.charge_id,
                round(original_end_drift, 3)
                if original_end_drift is not None
                else None,
            )
        return saved

    def _find_late_last_charge_archive_candidate(
        self,
        archived: list[dict[str, Any]],
        snapshot: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Find one archived local charge represented by a late FordPass dataset.

        During a Ford Connect outage the locally detected start can be much too
        late. Therefore the normal +/-15 minute start-time correlation is not
        suitable here. The completed charge end is the strongest anchor; end
        SOC and charging location are used as additional guards.

        Only archived records without an embedded FordPass snapshot are
        considered. This keeps the operation idempotent and prevents replacing
        a charge that was already enriched from another Last Charge dataset.
        """

        if not isinstance(snapshot, dict):
            return None

        ford_start, _ = self._fordpass_snapshot_times(snapshot)
        if ford_start is None:
            return None

        ford_last_soc = optional_float(
            self._snapshot_attribute(snapshot, "stateOfCharge", "lastSOC")
        )

        attributes = snapshot.get("attributes")
        location = (
            attributes.get("location")
            if isinstance(attributes, dict)
            else None
        )
        ford_latitude = (
            optional_float(location.get("latitude"))
            if isinstance(location, dict)
            else None
        )
        ford_longitude = (
            optional_float(location.get("longitude"))
            if isinstance(location, dict)
            else None
        )

        candidates: list[tuple[float, dict[str, Any]]] = []

        for item in archived:
            if not isinstance(item, dict):
                continue

            # Existing FordPass-enriched records are handled by the normal
            # embedded-snapshot repair path above.
            if isinstance(item.get("fordpass_last_charge"), dict):
                continue

            local_start = self._parse_fordpass_datetime(
                item.get("start_time")
            )
            closest = self._closest_fordpass_end(
                snapshot,
                self._local_charge_end_candidates(
                    item.get("end_time"),
                    item.get("completion_time"),
                ),
            )
            if closest is None:
                continue
            _, ford_end, _local_end, end_drift = closest
            if ford_end < ford_start:
                continue

            age_seconds = (dt_util.now() - ford_end).total_seconds()
            if (
                age_seconds < -300
                or age_seconds > LATE_LAST_CHARGE_MAX_AGE_SECONDS
            ):
                continue

            if end_drift > LATE_LAST_CHARGE_END_TOLERANCE_SECONDS:
                continue

            # A Ford Connect outage may make the local start later than the
            # real FordPass start. A local start far before FordPass, however,
            # is a strong sign that this is a different charging session.
            if local_start is not None:
                start_delay = (local_start - ford_start).total_seconds()
                if (
                    start_delay < -LATE_LAST_CHARGE_END_TOLERANCE_SECONDS
                    or start_delay
                    > LATE_LAST_CHARGE_MAX_START_DELAY_SECONDS
                ):
                    continue

                if (
                    local_start
                    > ford_end
                    + timedelta(
                        seconds=LATE_LAST_CHARGE_END_TOLERANCE_SECONDS
                    )
                ):
                    continue

            soc_drift = (
                self._end_soc_drift(item, ford_last_soc)
                if ford_last_soc is not None else None
            )
            if soc_drift is None:
                soc_drift = 0.0
            else:
                if soc_drift > LATE_LAST_CHARGE_SOC_TOLERANCE:
                    continue

            local_latitude = optional_float(item.get("end_latitude"))
            local_longitude = optional_float(item.get("end_longitude"))
            if local_latitude is None or local_longitude is None:
                local_latitude = optional_float(item.get("start_latitude"))
                local_longitude = optional_float(item.get("start_longitude"))

            location_distance = 0.0
            if (
                ford_latitude is not None
                and ford_longitude is not None
                and local_latitude is not None
                and local_longitude is not None
            ):
                location_distance = self._distance_meters(
                    ford_latitude,
                    ford_longitude,
                    local_latitude,
                    local_longitude,
                )
                if (
                    location_distance
                    > LATE_LAST_CHARGE_LOCATION_TOLERANCE_METERS
                ):
                    continue

            # End time is intentionally dominant. SOC and location only make
            # otherwise plausible candidates less attractive.
            score = (
                end_drift
                + soc_drift * 60.0
                + location_distance / 10.0
            )
            candidates.append((score, item))

        if not candidates:
            return None

        candidates.sort(key=lambda candidate: candidate[0])
        best_score, best = candidates[0]

        _LOGGER.debug(
            "Late Last Charge archive candidate: charge=%s score=%.1f",
            best.get("charge_id"),
            best_score,
        )
        return best

    async def _async_correct_archived_charge_from_late_snapshot(
        self,
        archived: list[dict[str, Any]],
        snapshot: dict[str, Any],
    ) -> bool:
        """Correct an existing local archive row from a late Last Charge."""

        candidate = self._find_late_last_charge_archive_candidate(
            archived,
            snapshot,
        )
        if candidate is None:
            return False

        charge = Charge.from_dict(candidate)
        if not charge.charge_id:
            return False

        original_start = self._parse_fordpass_datetime(charge.start_time)
        original_end = self._parse_fordpass_datetime(charge.end_time)
        original_start_soc = charge.start_soc
        original_end_soc = charge.end_soc

        # Keep the existing charge_id. Other stored objects may already refer
        # to this archive row, while start_time itself may safely be corrected.
        charge.fordpass_last_charge = dict(snapshot)
        charge.fordpass_pending = False
        charge.data_source = "fordpass"

        self._apply_fordpass_snapshot_session_values(
            charge,
            snapshot,
            allow_start_drift=True,
        )

        self._update_charge_energy_values(charge)

        # Automatic Home tariff values must follow the corrected vehicle
        # energy. Manual/OCR costs remain protected by the central calculator.
        await self._apply_home_charging_costs(charge)

        corrected = charge.to_dict()
        saved = await self.storage.update_charge(
            charge.charge_id,
            corrected,
        )
        if not saved:
            _LOGGER.error(
                "Late FordPass Last Charge correction could not update %s",
                charge.charge_id,
            )
            return False

        await self.history.refresh_statistics()

        # If FordPass moves the real start across midnight, rebuild both the
        # old and the corrected Journey day so the charge is removed/added in
        # the right archive.
        affected_dates = set()
        for value in (original_start, charge.start_time):
            parsed = self._parse_fordpass_datetime(value)
            if parsed is not None:
                affected_dates.add(dt_util.as_local(parsed).date())

        if self.journey_rebuilder is not None:
            for journey_date in sorted(affected_dates):
                try:
                    await self.journey_rebuilder.async_rebuild_journeys(
                        start_date=journey_date,
                        end_date=journey_date,
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.exception(
                        "Journey rebuild failed after late Last Charge "
                        "correction for %s",
                        journey_date,
                    )

        self._schedule_coordinator_update(self._read_vehicle_state())

        _LOGGER.info(
            "Late FordPass Last Charge corrected archived session %s: "
            "start %s -> %s, end %s -> %s, SOC %s->%s -> %s->%s",
            charge.charge_id,
            original_start.isoformat() if original_start else None,
            charge.start_time,
            original_end.isoformat() if original_end else None,
            charge.end_time,
            original_start_soc,
            original_end_soc,
            charge.start_soc,
            charge.end_soc,
        )
        return True

    async def _async_user_repaired_charge_ids(self) -> set[str]:
        """Charges with a repair in the change log that was not undone."""
        database = getattr(self.storage, "database", None)
        if database is None:
            return set()
        from .repairs import repaired_charge_ids

        try:
            return await self.hass.async_add_executor_job(
                repaired_charge_ids, str(database.db_path), database.vehicle_id
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Could not read the change log of repairs")
            return set()

    async def _async_reconcile_last_charge_archive(self) -> None:
        """Repair stale charge data and backfill a recent missing Last Charge."""

        archived = await self.storage.load_archived_charges()
        # Values corrected by the user must not be replaced by FordPass again.
        user_repaired = await self._async_user_repaired_charge_ids()
        repaired = False
        for item in archived:
            if isinstance(item, dict) and item.get("charge_id") not in user_repaired:
                repaired = (
                    await self._async_repair_archived_charge_from_snapshot(item)
                    or repaired
                )

        if repaired:
            archived = await self.storage.load_archived_charges()
            await self.history.refresh_statistics()

        if self.current_charge is not None:
            return

        snapshot = self.last_charge_snapshot
        if not isinstance(snapshot, dict):
            return

        # First try to enrich/correct an already archived local session. This
        # is intentionally before the 6h missing-charge backfill gate: FordPass
        # may not publish the final Last Charge object until the cable is
        # unplugged many hours after charging itself completed.
        if await self._async_correct_archived_charge_from_late_snapshot(
            archived,
            snapshot,
        ):
            return

        # Never synthesize a completed charge while the vehicle is currently
        # reporting an active charging session.
        if str(self._read_vehicle_state().get("charging") or "").upper() == "IN_PROGRESS":
            return

        ford_start, ford_end = self._fordpass_snapshot_times(snapshot)
        if ford_start is None or ford_end is None:
            return

        # Startup backfill is intentionally narrow: only a very recent final
        # FordPass dataset can be imported automatically.
        age_seconds = (dt_util.now() - ford_end).total_seconds()
        if age_seconds < -300 or age_seconds > 6 * 3600:
            return

        if any(
            self._archived_charge_represents_snapshot(item, snapshot)
            for item in archived
            if isinstance(item, dict)
        ):
            return

        recovered = self._charge_from_fordpass_snapshot(snapshot)
        if recovered is None:
            return

        if await self._charge_id_is_archived(recovered.charge_id):
            return

        _LOGGER.warning(
            "Recovering recent FordPass Last Charge missing from archive: %s",
            recovered.charge_id,
        )
        self.current_charge = recovered
        await self.storage.save_current_charge(recovered.to_dict())
        await self._finalize_charge(self._read_vehicle_state())

    def _last_charge_matches_current_charge(
        self,
        snapshot: dict[str, Any] | None,
    ) -> bool:
        """Return whether the FordPass dataset belongs to the local charge."""

        charge = self.current_charge
        if charge is None or snapshot is None:
            return False

        if (
            self.last_charge_signature
            == charge.last_charge_baseline_signature
        ):
            return False

        local_start = self._parse_fordpass_datetime(charge.start_time)
        local_end = self._parse_fordpass_datetime(charge.end_time)

        if local_start is None or local_end is None:
            _LOGGER.warning(
                "Cannot match Last Charge dataset because local charge "
                "timestamps are unavailable"
            )
            return False

        # Compare with the transfer end as well as the plug-out end: when the
        # plug stayed connected after completion, charge.end_time is plug-out.
        closest = self._closest_fordpass_end(
            snapshot,
            self._local_charge_end_candidates(
                charge.end_time,
                charge.completion_time,
            ),
        )
        if closest is not None:
            ford_start, ford_end, local_end, _drift = closest
        else:
            ford_start, ford_end = self._fordpass_snapshot_times(
                snapshot,
                reference_end=local_end,
            )

        # If FordPass does not expose usable times, the new signature remains
        # the fallback freshness check.
        if ford_start is None and ford_end is None:
            return True

        tolerance_seconds = 900

        if ford_start is None:
            ford_start = ford_end
        if ford_end is None:
            ford_end = ford_start

        # The previous interval-overlap check could accept an old FordPass
        # dataset when a stale recovered charge accidentally spanned multiple
        # days. The charge end is the strongest correlation point and must be
        # close to FordPass. When both starts are available, validate those as
        # well.
        end_matches = abs(
            (ford_end - local_end).total_seconds()
        ) <= tolerance_seconds
        start_matches = abs(
            (ford_start - local_start).total_seconds()
        ) <= tolerance_seconds

        matches = end_matches and start_matches

        if not matches:
            _LOGGER.debug(
                "Ignoring non-matching Last Charge dataset: "
                "local=%s..%s fordpass=%s..%s",
                local_start,
                local_end,
                ford_start,
                ford_end,
            )

        return matches

    async def _async_last_charge_stabilized(self) -> None:
        """Validate and apply a stable FordPass Last Charge dataset."""

        async with self._charge_lock:
            if not self.waiting_for_last_charge:
                return

            if self.current_charge is None:
                self._stop_waiting_for_last_charge()
                return

            if not self._last_charge_matches_current_charge(
                self.last_charge_snapshot
            ):
                # Keep waiting. A later FordPass update can still match.
                return

            self.current_charge.fordpass_last_charge = (
                dict(self.last_charge_snapshot)
                if self.last_charge_snapshot is not None
                else None
            )
            charge_log_id = self._charge_log_snapshot_id(
                self.last_charge_snapshot
            )
            if charge_log_id:
                self.current_charge.fordpass_charge_id = charge_log_id
            self.current_charge.data_source = "fordpass"
            self.current_charge.fordpass_pending = False

            state = self._read_vehicle_state()

            await self.storage.save_current_charge(
                self.current_charge.to_dict()
            )

            self._stop_waiting_for_last_charge()
            await self._finalize_charge(state)

        # Link the FordPass session ID if the charge log already lists it.
        self._schedule_charge_log_reconcile()

    async def _async_last_charge_match_timed_out(self) -> None:
        """Finalize with local data when FordPass provides no matching record."""

        _LOGGER.info(
            "FordPass Last Charge hard timeout reached; finalizing locally"
        )

        async with self._charge_lock:
            if not self.waiting_for_last_charge:
                return

            if self.current_charge is None:
                self._stop_waiting_for_last_charge()
                return

            charge_id = self.current_charge.charge_id
            self.current_charge.fordpass_last_charge = None
            self.current_charge.fordpass_pending = False
            self.current_charge.data_source = "local"

            state = self._read_vehicle_state()

            await self.storage.save_current_charge(
                self.current_charge.to_dict()
            )

            self._stop_waiting_for_last_charge()
            await self._finalize_charge(state)

            _LOGGER.info(
                "No matching FordPass Last Charge data received within %ss; "
                "charging session %s saved with local data",
                self.last_charge_match_timeout,
                charge_id,
            )

        # FordPass may list the session in its charge log later; that update
        # corrects this charge. Also check what the log already holds.
        self._schedule_charge_log_reconcile()
