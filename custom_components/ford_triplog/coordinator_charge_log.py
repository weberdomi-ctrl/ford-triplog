"""FordPass charge log: exact matching and recovery of charging sessions.

Mixin for FordTriplogCoordinator. FordPass exposes the energy transfer log
("Lade Log" / charge log) as a sensor whose ``etl`` attribute lists the last
charging sessions, newest first. Each entry has the same fields as the
FordPass Last Charge dataset plus a stable ``id``.

The ID links a Ford Triplog charge to exactly one FordPass session:

1. An entry whose ID is already stored on a charge is done.
2. Otherwise a charge that represents the entry is linked (and, while recent,
   corrected from FordPass like a late Last Charge).
3. A recent entry with no matching or overlapping charge was missed, for
   example while Home Assistant was offline, and is recovered.

Every step is idempotent: once linked, an entry is never applied again.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import State
from homeassistant.util import dt as dt_util

from .utils import optional_float


# Log under the coordinator logger so log output stays in one place.
_LOGGER = logging.getLogger(f"{__package__}.coordinator")

# Only entries this recent are corrected or recovered. Older entries are only
# linked by ID, so enabling the charge log never rewrites old history.
CHARGE_LOG_MAX_AGE_SECONDS = 7 * 24 * 3600
# A charge within this margin of a FordPass session counts as overlapping.
CHARGE_LOG_OVERLAP_TOLERANCE_SECONDS = 900
# Link-only rule for sessions whose FordPass end is the plug-out time after
# a long pause: same start, same SOC range, same place.
CHARGE_LOG_LINK_START_TOLERANCE_SECONDS = 900
CHARGE_LOG_LINK_SOC_TOLERANCE = 2.0
CHARGE_LOG_LINK_LOCATION_TOLERANCE_METERS = 1000.0


class ChargeLogMixin:
    """FordPass charge log: exact matching and recovery of charging sessions."""

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _charge_log_entries(state: State | None) -> list[dict[str, Any]]:
        """Return the charge log entries (newest first) with a usable ID."""

        if state is None:
            return []
        raw = state.attributes.get("etl")
        if not isinstance(raw, list):
            return []

        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            event_type = str(item.get("eventType") or "ChargeData")
            if event_type != "ChargeData":
                continue
            entry_id = str(item.get("id") or "").strip()
            if not entry_id or entry_id in seen:
                continue
            seen.add(entry_id)
            entries.append(dict(item))
        return entries

    @staticmethod
    def _charge_log_snapshot(entry: dict[str, Any]) -> dict[str, Any]:
        """Return one charge log entry in Last Charge dataset format."""

        energy = entry.get("energyConsumed")
        return {
            "state": str(energy) if energy is not None else "unknown",
            "attributes": dict(entry),
        }

    @staticmethod
    def _charge_log_snapshot_id(snapshot: Any) -> str | None:
        """Return the FordPass session ID embedded in a dataset, if any."""

        if not isinstance(snapshot, dict):
            return None
        attributes = snapshot.get("attributes")
        if not isinstance(attributes, dict):
            return None
        value = str(attributes.get("id") or "").strip()
        return value or None

    @classmethod
    def _charge_log_known_id(cls, item: dict[str, Any]) -> str | None:
        """Return the FordPass session ID already linked to a stored charge."""

        value = str(item.get("fordpass_charge_id") or "").strip()
        if value:
            return value
        return cls._charge_log_snapshot_id(item.get("fordpass_last_charge"))

    @staticmethod
    def _charge_log_signature(state: State | None) -> str:
        """Return a comparison value for the charge log content."""

        if state is None:
            return "null"
        return json.dumps(
            state.attributes.get("etl"),
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )

    # ------------------------------------------------------------------
    # State changes
    # ------------------------------------------------------------------

    def _handle_charge_log_state_change(self, new_state: State | None) -> None:
        """React to a changed FordPass charge log."""

        signature = self._charge_log_signature(new_state)
        if signature == self.charge_log_signature:
            return
        self.charge_log_signature = signature

        entries = self._charge_log_entries(new_state)
        if not entries:
            return

        if self.waiting_for_last_charge and self.current_charge is not None:
            # The newest entry is the FordPass dataset of the charge that just
            # ended. Treat it like a Last Charge update; the normal matching
            # and stabilization decide whether it belongs to this charge.
            snapshot = self._charge_log_snapshot(entries[0])
            if not self._charge_log_snapshot_matches_current(snapshot):
                return
            self.last_charge_snapshot = snapshot
            self.last_charge_signature = json.dumps(
                snapshot, sort_keys=True, separators=(",", ":"), default=str
            )
            _LOGGER.debug(
                "Charge log entry %s matches the charge waiting for FordPass data",
                entries[0].get("id"),
            )
            self._restart_last_charge_timer()
            return

        self._schedule_charge_log_reconcile()

    def _charge_log_snapshot_matches_current(
        self, snapshot: dict[str, Any]
    ) -> bool:
        """Return whether a charge log entry belongs to the waiting charge."""

        previous = self.last_charge_signature
        try:
            # _last_charge_matches_current_charge rejects the baseline
            # signature; an entry from the charge log is never the baseline.
            self.last_charge_signature = "charge_log"
            return self._last_charge_matches_current_charge(snapshot)
        finally:
            self.last_charge_signature = previous

    def _schedule_charge_log_reconcile(self) -> None:
        """Run the charge log reconciliation in the background."""

        if not self.charge_log_entity:
            return
        self.hass.async_create_task(self._async_reconcile_charge_log())

    async def _async_reconcile_charge_log(self) -> None:
        """Link, correct or recover charges from the FordPass charge log."""

        async with self._charge_lock:
            await self._async_reconcile_charge_log_unlocked()

    # ------------------------------------------------------------------
    # Reconciliation
    # ------------------------------------------------------------------

    async def _async_reconcile_charge_log_unlocked(self) -> None:
        """Reconcile all charge log entries, oldest first."""

        if not self.charge_log_entity:
            return
        if self.waiting_for_last_charge or self.current_charge is not None:
            return

        entries = self._charge_log_entries(
            self.hass.states.get(self.charge_log_entity)
        )
        if not entries:
            return

        counts = {"known": 0, "linked": 0, "corrected": 0, "recovered": 0, "skipped": 0}
        for entry in reversed(entries):
            result = await self._async_apply_charge_log_entry(entry)
            counts[result] = counts.get(result, 0) + 1
            if self.current_charge is not None:
                # A charge started meanwhile; continue on the next update.
                break

        if counts["linked"] or counts["corrected"] or counts["recovered"]:
            _LOGGER.info(
                "FordPass charge log reconciled: %s entries, known=%s linked=%s "
                "corrected=%s recovered=%s skipped=%s",
                len(entries),
                counts["known"],
                counts["linked"],
                counts["corrected"],
                counts["recovered"],
                counts["skipped"],
            )
        else:
            _LOGGER.debug(
                "FordPass charge log reconciled: %s entries, nothing to do (%s)",
                len(entries),
                counts,
            )

    async def _async_apply_charge_log_entry(self, entry: dict[str, Any]) -> str:
        """Apply one charge log entry. Returns what was done."""

        entry_id = str(entry.get("id"))
        snapshot = self._charge_log_snapshot(entry)
        ford_start, ford_end = self._fordpass_snapshot_times(snapshot)
        if ford_start is None or ford_end is None:
            return "skipped"

        archived = [
            item
            for item in await self.storage.load_archived_charges()
            if isinstance(item, dict)
        ]

        # 1. Already linked.
        if any(self._charge_log_known_id(item) == entry_id for item in archived):
            return "known"

        unlinked = [item for item in archived if not self._charge_log_known_id(item)]
        age_seconds = (dt_util.now() - ford_end).total_seconds()
        recent = -300 <= age_seconds <= CHARGE_LOG_MAX_AGE_SECONDS

        # 2. A recent local charge without FordPass data: correct it from the
        #    entry, exactly like a late Last Charge. The embedded dataset
        #    carries the ID, which links the charge.
        if recent and await self._async_correct_archived_charge_from_late_snapshot(
            unlinked,
            snapshot,
        ):
            await self._async_store_charge_log_id_for_snapshot(snapshot, entry_id)
            return "corrected"

        # 3. A charge that represents the entry (already enriched from Last
        #    Charge, or too old to correct): link the ID only.
        for item in unlinked:
            if self._archived_charge_represents_snapshot(
                item, snapshot
            ) or self._charge_log_same_start_and_soc(item, snapshot):
                if await self._async_link_charge_log_id(item, entry_id):
                    return "linked"
                return "skipped"

        if not recent:
            return "skipped"

        # 4. Never invent a charge that overlaps an existing one, and never
        #    while the vehicle is charging.
        if self._charge_log_overlapping_charge(archived, ford_start, ford_end):
            _LOGGER.debug(
                "Charge log entry %s overlaps an archived charge; not recovered",
                entry_id,
            )
            return "skipped"
        if str(self._read_vehicle_state().get("charging") or "").upper() == "IN_PROGRESS":
            return "skipped"

        # 5. Recover the missed session.
        recovered = self._charge_from_fordpass_snapshot(snapshot)
        if recovered is None or not recovered.charge_id:
            return "skipped"
        if await self._charge_id_is_archived(recovered.charge_id):
            return "skipped"
        recovered.fordpass_charge_id = entry_id

        _LOGGER.warning(
            "Recovering FordPass charge log session missing from archive: "
            "%s (FordPass id %s)",
            recovered.charge_id,
            entry_id,
        )
        self.current_charge = recovered
        await self.storage.save_current_charge(recovered.to_dict())
        await self._finalize_charge(self._read_vehicle_state())
        return "recovered"

    def _charge_log_same_start_and_soc(
        self,
        item: dict[str, Any],
        snapshot: dict[str, Any],
    ) -> bool:
        """Return whether a charge has the same start, SOC range and place.

        FordPass sometimes reports the plug-out time as the end of a session
        that charged with pauses, hours after the local completion. Start,
        SOC range and place still identify the session. Used to link the ID
        only; no values are taken over.
        """

        ford_start, _ = self._fordpass_snapshot_times(snapshot)
        local_start = self._parse_fordpass_datetime(item.get("start_time"))
        if ford_start is None or local_start is None:
            return False
        if (
            abs((local_start - ford_start).total_seconds())
            > CHARGE_LOG_LINK_START_TOLERANCE_SECONDS
        ):
            return False

        for local_key, ford_key in (("start_soc", "firstSOC"), ("end_soc", "lastSOC")):
            local_soc = optional_float(item.get(local_key))
            ford_soc = optional_float(
                self._snapshot_attribute(snapshot, "stateOfCharge", ford_key)
            )
            if local_soc is None or ford_soc is None:
                return False
            drift = (
                self._end_soc_drift(item, ford_soc)
                if local_key == "end_soc" else abs(local_soc - ford_soc)
            )
            if drift > CHARGE_LOG_LINK_SOC_TOLERANCE:
                return False

        attributes = snapshot.get("attributes")
        location = attributes.get("location") if isinstance(attributes, dict) else None
        if isinstance(location, dict):
            ford_lat = optional_float(location.get("latitude"))
            ford_lon = optional_float(location.get("longitude"))
            local_lat = optional_float(item.get("end_latitude") or item.get("start_latitude"))
            local_lon = optional_float(item.get("end_longitude") or item.get("start_longitude"))
            if None not in (ford_lat, ford_lon, local_lat, local_lon):
                distance = self._distance_meters(ford_lat, ford_lon, local_lat, local_lon)
                if distance > CHARGE_LOG_LINK_LOCATION_TOLERANCE_METERS:
                    return False
        return True

    def _charge_log_overlapping_charge(
        self,
        archived: list[dict[str, Any]],
        ford_start: datetime,
        ford_end: datetime,
    ) -> dict[str, Any] | None:
        """Return an archived charge overlapping the FordPass session."""

        margin = timedelta(seconds=CHARGE_LOG_OVERLAP_TOLERANCE_SECONDS)
        for item in archived:
            local_start = self._parse_fordpass_datetime(item.get("start_time"))
            local_end = self._parse_fordpass_datetime(item.get("end_time"))
            if local_start is None:
                continue
            if local_end is None or local_end < local_start:
                local_end = local_start
            if local_start <= ford_end + margin and local_end >= ford_start - margin:
                return item
        return None

    async def _async_link_charge_log_id(
        self,
        item: dict[str, Any],
        entry_id: str,
    ) -> bool:
        """Store the FordPass session ID on an archived charge."""

        charge_id = str(item.get("charge_id") or "").strip()
        if not charge_id:
            return False
        if not await self.storage.update_charge(
            charge_id, {"fordpass_charge_id": entry_id}
        ):
            return False
        _LOGGER.info(
            "Linked charge %s to FordPass charge log id %s",
            charge_id,
            entry_id,
        )
        return True

    async def _async_store_charge_log_id_for_snapshot(
        self,
        snapshot: dict[str, Any],
        entry_id: str,
    ) -> None:
        """Store the ID explicitly on the charge a correction just embedded."""

        for item in await self.storage.load_archived_charges():
            if not isinstance(item, dict):
                continue
            if self._charge_log_snapshot_id(item.get("fordpass_last_charge")) != entry_id:
                continue
            if item.get("fordpass_charge_id") == entry_id:
                return
            await self.storage.update_charge(
                str(item.get("charge_id")), {"fordpass_charge_id": entry_id}
            )
            return
