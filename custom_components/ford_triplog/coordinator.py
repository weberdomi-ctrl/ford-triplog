"""
Ford Triplog

Coordinator

Version: 2.4.0
Build: 24404 - 2.4 Final

Changes:
- Preserves signed trip energy so net recuperation reduces consumption totals.
- Passes configured battery capacity to History for legacy-trip correction.
- Corrects an already archived local charging session when FordPass Last Charge
  arrives only after the normal 300s wait has expired (for example on unplug).
- Matches the late FordPass dataset primarily by charge end, end SOC and
  location, so a Ford Connect outage may have delayed the locally detected start.
- Keeps the existing charge_id stable, recalculates energy/cost values and
  rebuilds affected Journey days after the correction.
- Ignores temporary unknown/unavailable/Unsupported ignition and charging states
  for transition detection so Ford Connect API gaps cannot split trips or charges.
- Gives user-defined charging locations priority over OSM already at charge start.
- Prevents late FordPass Last Charge recovery from creating a duplicate when
  Ford reports an inconsistent energyTransferDuration.end timestamp.
- Correlates Last Charge timing against the local completed charge and uses the
  energy-transfer duration as a fallback when Ford end timestamps are implausible.
- Uses shared optional_float() after Charge helper refactor; fixes startup AttributeError.
- Discards stale current_charge recovery records that are already archived.
- Prevents an archived charge ID from blocking a newly started charging session.
- Requires FordPass Last Charge end timestamps to match the local charge end.
- Recovers a very recent missing FordPass Last Charge after restart when safe.
- Repairs grossly corrupted archived charge end data from its embedded FordPass snapshot.
- Removes a duplicate pending-charge timeout resume call.
- Keeps the Build 23030 trip transition race guard.
- Re-runs recent Last Charge archive reconciliation when FordPass publishes
  the completed ChargeData only after Ford Triplog startup.
- Uses matching FordPass Last Charge begin/end timestamps as the canonical
  charging-session timestamps before the session is archived.
- Repairs archived charges whose embedded Last Charge proves a timestamp drift,
  including small end-time races that could break Journey chronology.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import Event, HomeAssistant, State
from homeassistant.components import persistent_notification
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .geo import FordTriplogGeo
from .history import FordTriplogHistory
from .storage import FordTriplogStorage
from .trip import Trip
from .charge import Charge
from .utils import optional_float
from .fordpass_gps_timestamp import (
    gps_sensor_entity_id,
    resolve_oem_gps_timestamp,
    read_independent_oem_gps_position,
)
from .route_quality import numeric as gps_numeric
from .trip_start_position import (
    coordinates as valid_gps_coordinates,
    parking_snapshot,
    parking_anchor,
    refresh_parking_snapshot,
    stabilize_parking_snapshot,
    confirmed_post_off_oem_parking_fix,
    pending_ignition_off_parking_snapshot,
    latest_pre_off_route_point,
    PARK_OEM_PHONE_MAX_AGE_SECONDS,
    verified_charging_origin,
)
from .charging_costs import FordTriplogChargingCostCalculator
from .charging_location_resolver import ChargingLocationResolver
from .pending_charging_site_storage import PendingChargingSiteStorage
from .user_charging_site_storage import UserChargingSiteStorage
from .user_place_storage import FordTriplogUserPlaceStorage
from .charging_site_lookup import (
    ChargingSiteLookup,
)

from .const import (
    CONF_BATTERY_CAPACITY,
    CONF_VEHICLE_ID,
    DEFAULT_BATTERY_CAPACITY_KWH,
    CONF_IGNITION,
    CONF_ODOMETER,
    CONF_TRACKER,
    CONF_SOC,
    CONF_CHARGING,
    CONF_PLUG_STATUS,
    CONF_JOURNEY_HOME_ZONE,
    CONF_LAST_CHARGE,
    DEFAULT_CHARGE_MATCH_TIMEOUT,
    DEFAULT_LAST_CHARGE_STABLE_TIME,
    DEFAULT_VEHICLE_SOURCE_UNAVAILABLE_GRACE_SECONDS,
    VEHICLE_SOURCE_HEALTH_DEGRADED,
    VEHICLE_SOURCE_HEALTH_GRACE,
    VEHICLE_SOURCE_HEALTH_HEALTHY,
    VEHICLE_SOURCE_HEALTH_UNAVAILABLE,
    VEHICLE_SOURCE_HEALTH_UNKNOWN,
    SMART_TRIP_TIMEOUT,
    SIGNAL_VEHICLE_DATA_UPDATED,
)

from .coordinator_charging_sites import ChargingSiteMixin
from .coordinator_last_charge import LastChargeMixin
from .coordinator_charge_meters import ChargeMeterMixin
from .coordinator_charge_session import ChargeSessionMixin

_LOGGER = logging.getLogger(__name__)

STABLE_INTERVAL = 2
STABLE_TIMEOUT = 20
TRIP_END_ODOMETER_TIMEOUT = 30
GPS_UPDATE_TIMEOUT = 60

# The MEB battery-management system can revise SOC shortly after charging
# actually begins. AC can safely use a later value after two minutes because
# little real energy has entered the battery. DC is sampled much earlier and
# retained as a comparison candidate because real SOC rises quickly.
TRIP_END_GPS_MAX_DISTANCE_METERS = 250
TRIP_END_ROUTE_MAX_AGE_SECONDS = 20

# A vehicle tracker can legitimately expose a GPS fix older than 60 seconds
# while a driver enters, buckles up or configures navigation. A single fresh
# auxiliary route point is NOT proof of the ignition-ON parking location.
# Persist an ignition-OFF parking anchor and only correct a stale start if two
# independent fresh sources agree before the car can plausibly have moved.
TRIP_START_GPS_STALE_SECONDS = 60
TRIP_START_GPS_CORRECTION_WINDOW_SECONDS = 60
TRIP_START_GPS_CORRECTION_DISTANCE_METERS = 250
TRIP_START_GPS_FRESH_TOLERANCE_SECONDS = 5
TRIP_START_GPS_MAX_PLAUSIBLE_SPEED_MPS = 60.0
TRIP_START_GPS_PLAUSIBILITY_BUFFER_METERS = 250
TRIP_START_CORROBORATION_SECONDS = 2.0
TRIP_START_CORROBORATION_RADIUS_METERS = 40.0
TRIP_START_ZONE_MAX_GPS_AGE_SECONDS = 12 * 3600


# A late FordPass Last Charge update is safer to correlate by the completed
# charging end than by the locally detected start. Ford Connect outages can
# delay the local start by a long time while the final COMPLETED edge is still
# accurate.

DEFAULT_CHARGING_SITE_RADIUS_METERS = 10

CONF_HOME_TARIFF_ENABLED = "home_tariff_enabled"
CONF_HOME_TARIFF_SUMMER_PRICE = "home_tariff_summer_price"
CONF_HOME_TARIFF_WINTER_PRICE = "home_tariff_winter_price"
CONF_HOME_TARIFF_CURRENCY = "home_tariff_currency"

DEFAULT_HOME_ZONE_ENTITY_ID = "zone.home"
DEFAULT_HOME_TARIFF_SUMMER_PRICE = 0.28
DEFAULT_HOME_TARIFF_WINTER_PRICE = 0.38
DEFAULT_HOME_TARIFF_CURRENCY = "CHF"


class FordTriplogCoordinator(
    ChargingSiteMixin,
    LastChargeMixin,
    ChargeMeterMixin,
    ChargeSessionMixin,
    DataUpdateCoordinator,
):
    def __init__(self, hass: HomeAssistant,
                 storage: FordTriplogStorage,
                 config: dict[str, Any],
                 geo: FordTriplogGeo) -> None:
        super().__init__(hass, _LOGGER, name="Ford Triplog")
        self.hass = hass
        self.storage = storage
        self.config = config
        self.battery_capacity = float(
            config.get(
                CONF_BATTERY_CAPACITY,
                DEFAULT_BATTERY_CAPACITY_KWH,
            )
        )
        _LOGGER.debug(
            "Battery capacity: %.1f kWh",
            self.battery_capacity,
        )
        self.history = FordTriplogHistory(
            storage,
            battery_capacity_kwh=self.battery_capacity,
        )
        self.geo = geo
        self.charging_cost_calculator = FordTriplogChargingCostCalculator(
            hass,
            config,
        )

        self.user_charging_site_storage = UserChargingSiteStorage(hass)
        self.user_place_storage = FordTriplogUserPlaceStorage(hass)
        self.pending_charging_site_storage = PendingChargingSiteStorage(hass)

        self.charging_location_resolver = ChargingLocationResolver(
            hass,
            config,
            self.user_charging_site_storage,
            self.pending_charging_site_storage,
        )

        self.charging_site_radius = int(
            config.get(
                "charging_site_radius",
                DEFAULT_CHARGING_SITE_RADIUS_METERS,
            )
        )
        self.charging_site_lookup: ChargingSiteLookup | None = None

        # Automatic home charging cost infrastructure.
        self.home_tariff_enabled = bool(
            config.get(CONF_HOME_TARIFF_ENABLED, False)
        )
        self.home_zone_entity_id = str(
            config.get(
                CONF_JOURNEY_HOME_ZONE,
                DEFAULT_HOME_ZONE_ENTITY_ID,
            )
            or DEFAULT_HOME_ZONE_ENTITY_ID
        ).strip()
        self.home_tariff_summer_price = max(
            0.0,
            float(
                config.get(
                    CONF_HOME_TARIFF_SUMMER_PRICE,
                    DEFAULT_HOME_TARIFF_SUMMER_PRICE,
                )
            ),
        )
        self.home_tariff_winter_price = max(
            0.0,
            float(
                config.get(
                    CONF_HOME_TARIFF_WINTER_PRICE,
                    DEFAULT_HOME_TARIFF_WINTER_PRICE,
                )
            ),
        )
        self.home_tariff_currency = str(
            config.get(
                CONF_HOME_TARIFF_CURRENCY,
                DEFAULT_HOME_TARIFF_CURRENCY,
            )
            or DEFAULT_HOME_TARIFF_CURRENCY
        ).strip().upper()

        self.smart_trip_timeout = int(
        config.get("smart_trip_timeout", SMART_TRIP_TIMEOUT)
)


        self.current_trip: Trip | None = None
        self.current_charge: Charge | None = None
        self.last_completed_trip: Trip | None = None

        self.vehicle_state: dict[str, Any] = {}

        self.last_ignition = False
        self.last_charging = False

        # Optional Ford EV plug-state capability. This is auto-detected at
        # runtime for Ford Connect/FordPass and is not part of the config flow.
        # A valid CONNECTED state keeps one physical plug session open across
        # COMPLETED/READY -> IN_PROGRESS cycles such as preconditioning.
        self.plug_entity: str | None = config.get(CONF_PLUG_STATUS)
        self.last_plug_connected: bool | None = None

        # FordPass 'Last Charge' sensor (Version 1.5 preparation).
        self.last_charge_entity: str | None = config.get(CONF_LAST_CHARGE)
        self.last_charge_snapshot: dict[str, Any] | None = None
        self.last_charge_signature: str | None = None

        # Last Charge stabilization infrastructure.
        # Phase 3 waits for the complete Last Charge dataset to stabilize
        # before the charging session is finalized.
        self.waiting_for_last_charge = False
        self.last_charge_stable_time = int(
            config.get(
                "last_charge_stable_time",
                DEFAULT_LAST_CHARGE_STABLE_TIME,
            )
        )
        self.last_charge_timer: asyncio.TimerHandle | None = None
        self.last_charge_match_timeout = int(
            config.get(
                "charge_match_timeout",
                DEFAULT_CHARGE_MATCH_TIMEOUT,
            )
        )
        self.last_charge_timeout_timer: asyncio.TimerHandle | None = None

        self.remove_listener = None
        self._external_meter_unsub = None
        self._dynamic_price_unsub = None

        # Prevent overlapping charge handlers from changing current_charge
        # while another handler is awaiting Home Assistant or file I/O.
        self._charge_lock = asyncio.Lock()

        # Defensive guard against finalizing the same charging session twice.
        self._charge_finalizing = False
        self._trip_finishing = False
        # An ignition ON edge can arrive while the Smart Trip timeout is
        # still archiving the previous trip. Do not drop that new start.
        self._smart_trip_finalizing = False
        self._trip_start_deferred = False
        self._charge_start_soc_task: asyncio.Task | None = None

        # Coalesce rapid coordinator publishes. FordPass/Home Assistant can
        # update several watched entities within a few milliseconds. The
        # transition handling still runs for every event, but sensors only
        # need the latest resulting vehicle state once per burst.
        self._publish_delay_seconds = 0.25
        self._publish_handle: asyncio.TimerHandle | None = None
        self._pending_publish_data: dict[str, Any] | None = None

        # Pair the configured FordPass tracker with its own GPS JSON sensor.
        # Other tracker integrations keep their existing timestamp behavior.
        self._fordpass_gps_sensor_entity = gps_sensor_entity_id(config.get(CONF_TRACKER))

        # Vehicle-source health monitoring. A full source outage is only
        # declared when every configured live vehicle entity is unavailable
        # for the complete grace period. Individual missing entities are
        # reported as degraded but do not trigger an outage. Last Charge is
        # intentionally excluded because it is a historical snapshot and may
        # remain available while the live API is down.
        self.vehicle_source_health = VEHICLE_SOURCE_HEALTH_UNKNOWN
        self.vehicle_source_unavailable_since: datetime | None = None
        self.vehicle_source_unavailable_entities: list[str] = []
        self.vehicle_source_monitored_entities: tuple[str, ...] = tuple(
            dict.fromkeys(
                entity_id
                for entity_id in (
                    config.get(CONF_IGNITION),
                    config.get(CONF_ODOMETER),
                    config.get(CONF_TRACKER),
                    config.get(CONF_SOC),
                    config.get(CONF_CHARGING),
                )
                if entity_id
            )
        )
        self.vehicle_source_unavailable_grace_seconds = int(
            config.get(
                "vehicle_source_unavailable_grace_seconds",
                DEFAULT_VEHICLE_SOURCE_UNAVAILABLE_GRACE_SECONDS,
            )
        )
        self._vehicle_source_health_timer: asyncio.TimerHandle | None = None
        self._vehicle_source_outage_notified = False


        # Smart Trip
        self.trip_pause_time: float | None = None
        self.trip_pause_data: Trip | None = None
        self.smart_trip_timer: asyncio.TimerHandle | None = None
        self.trip_end_time = None
        self.trip_end_state: dict[str, Any] | None = None

        # Issue #14: signal tracker updates while a paused trip is waiting
        # for a fresh final GPS position.
        self._gps_update_event = asyncio.Event()

        # Issue #15: assigned during integration setup after the Journey
        # infrastructure has been initialized.
        self.journey_rebuilder: Any | None = None
        self.route_tracker: Any | None = None

        # Build 25015: remember one stale vehicle GPS start long enough for
        # the first fresh Route Tracker point to correct the Trip origin.
        self._trip_start_gps_provisional: dict[str, Any] | None = None
        # Build 25023: retain the authoritative vehicle start until the trip
        # is finalized. If the auxiliary Route Tracker later proves to be
        # detached from the vehicle, the original start can be restored.
        self._trip_start_gps_original: dict[str, Any] | None = None
        # Release 13: persisted GPS from the last actual ignition-OFF edge.
        self._last_parking_position: dict[str, Any] | None = None
        self._parking_write_task: asyncio.Task | None = None
        self._trip_start_position_locked = False
        self._trip_start_odometer: float | None = None
       

    @staticmethod
    def _vehicle_source_state_unavailable(state: State | None) -> bool:
        """Return whether a configured source entity is currently unusable."""

        if state is None:
            return True

        normalized = str(state.state or "").strip().lower()
        return normalized in {
            "",
            "unknown",
            "unavailable",
            "unsupported",
            "none",
            "null",
        }

    def _cancel_vehicle_source_health_timer(self) -> None:
        """Cancel the pending source-health grace timer."""

        if self._vehicle_source_health_timer is not None:
            self._vehicle_source_health_timer.cancel()
            self._vehicle_source_health_timer = None

    def _schedule_vehicle_source_health_timer(self, delay: float) -> None:
        """Schedule reevaluation when the outage grace period expires."""

        self._cancel_vehicle_source_health_timer()
        self._vehicle_source_health_timer = self.hass.loop.call_later(
            max(0.0, delay),
            self._vehicle_source_health_timeout,
        )

    def _vehicle_source_health_timeout(self) -> None:
        """Promote a persistent full-source outage after its grace period."""

        self._vehicle_source_health_timer = None
        self._evaluate_vehicle_source_health()
        self._schedule_coordinator_update(self.vehicle_state)

    def _evaluate_vehicle_source_health(self) -> None:
        """Update health state for the configured live vehicle source."""

        previous = self.vehicle_source_health
        monitored = self.vehicle_source_monitored_entities

        if not monitored:
            self._cancel_vehicle_source_health_timer()
            self.vehicle_source_unavailable_since = None
            self.vehicle_source_unavailable_entities = []
            self.vehicle_source_health = VEHICLE_SOURCE_HEALTH_UNKNOWN
            return

        unavailable = [
            entity_id
            for entity_id in monitored
            if self._vehicle_source_state_unavailable(
                self.hass.states.get(entity_id)
            )
        ]
        self.vehicle_source_unavailable_entities = unavailable

        if len(unavailable) == len(monitored):
            now = dt_util.utcnow()
            if self.vehicle_source_unavailable_since is None:
                self.vehicle_source_unavailable_since = now

            elapsed = max(
                0.0,
                (now - self.vehicle_source_unavailable_since).total_seconds(),
            )
            remaining = max(
                0.0,
                float(self.vehicle_source_unavailable_grace_seconds) - elapsed,
            )

            if remaining <= 0:
                self._cancel_vehicle_source_health_timer()
                self.vehicle_source_health = VEHICLE_SOURCE_HEALTH_UNAVAILABLE
            else:
                self.vehicle_source_health = VEHICLE_SOURCE_HEALTH_GRACE
                if self._vehicle_source_health_timer is None:
                    self._schedule_vehicle_source_health_timer(remaining)
        else:
            self._cancel_vehicle_source_health_timer()
            self.vehicle_source_unavailable_since = None
            self.vehicle_source_health = (
                VEHICLE_SOURCE_HEALTH_DEGRADED
                if unavailable
                else VEHICLE_SOURCE_HEALTH_HEALTHY
            )

        if self.vehicle_source_health != previous:
            if self.vehicle_source_health == VEHICLE_SOURCE_HEALTH_UNAVAILABLE:
                _LOGGER.warning(
                    "Vehicle source health changed: %s -> %s; unavailable=%s",
                    previous,
                    self.vehicle_source_health,
                    ", ".join(unavailable),
                )
                if not self._vehicle_source_outage_notified:
                    minutes = max(
                        1,
                        round(self.vehicle_source_unavailable_grace_seconds / 60),
                    )
                    persistent_notification.async_create(
                        self.hass,
                        (
                            "Die konfigurierte Fahrzeugdatenquelle ist seit "
                            f"mehr als {minutes} Minuten nicht verfügbar. "
                            "Bitte die Fahrzeug-Integration bzw. deren "
                            "Autorisierung prüfen."
                        ),
                        title="Ford Triplog – Fahrzeugdatenquelle nicht verfügbar",
                        notification_id="ford_triplog_vehicle_source_unavailable",
                    )
                    self._vehicle_source_outage_notified = True
                    _LOGGER.info(
                        "Vehicle source outage notification created"
                    )
            else:
                _LOGGER.info(
                    "Vehicle source health changed: %s -> %s; unavailable=%s",
                    previous,
                    self.vehicle_source_health,
                    ", ".join(unavailable) or "none",
                )
                if previous == VEHICLE_SOURCE_HEALTH_UNAVAILABLE:
                    self._vehicle_source_outage_notified = False
                    _LOGGER.info(
                        "Vehicle source outage notification state reset after recovery"
                    )

    def _schedule_coordinator_update(
        self,
        data: dict[str, Any],
    ) -> None:
        """Publish only the latest coordinator state from a rapid update burst."""

        self._pending_publish_data = dict(data)

        if self._publish_handle is not None:
            self._publish_handle.cancel()

        self._publish_handle = self.hass.loop.call_later(
            self._publish_delay_seconds,
            self._publish_coordinator_update,
        )

    def _publish_coordinator_update(self) -> None:
        """Publish the most recently queued coordinator state."""

        self._publish_handle = None
        data = self._pending_publish_data
        self._pending_publish_data = None

        if data is None:
            return

        self.async_set_updated_data(data)

        try:
            vehicle_id = int(self.config.get(CONF_VEHICLE_ID) or 1)
        except (TypeError, ValueError):
            vehicle_id = 1
        async_dispatcher_send(
            self.hass,
            SIGNAL_VEHICLE_DATA_UPDATED,
            max(1, vehicle_id),
        )

    async def async_setup(self):
        await self.storage.async_setup()
        await self.charging_cost_calculator.async_load_zone_tariff_cache()
        await self.user_charging_site_storage.async_setup()
        await self.user_place_storage.async_setup()
        await self.pending_charging_site_storage.async_setup()
        await self._async_setup_charging_site_lookup()

        self._last_parking_position = await self.storage.load_last_parking_position()
        if self._last_parking_position is not None:
            _LOGGER.debug(
                "Loaded last ignition-OFF parking GPS: timestamp=%s source=%s",
                self._last_parking_position.get("ignition_off_at"),
                self._last_parking_position.get("source"),
            )

        data = await self.storage.load_current_trip()
        if data:
            recovery = data.pop("_smart_trip_recovery", None)
            self.current_trip = Trip.from_dict(
                data,
                battery_capacity_kwh=self.battery_capacity,
            )

            if isinstance(recovery, dict) and recovery.get("paused"):
                self._restore_smart_trip_recovery(recovery)

          
        data = await self.storage.load_current_charge()
        if data:
            recovered_charge = Charge.from_dict(data)
            if await self._charge_id_is_archived(recovered_charge.charge_id):
                _LOGGER.warning(
                    "Discarding stale current charge recovery %s because "
                    "the same charge is already archived",
                    recovered_charge.charge_id,
                )
                await self.storage.delete_current_charge()
            else:
                self.current_charge = recovered_charge


        # Restore meter monitoring, but invalidate dynamic prices after a
        # restart: missed HA price transitions cannot be reconstructed safely.
        if self.current_charge is not None and self.current_charge.dynamic_price_sensor:
            if not self.current_charge.dynamic_price_finished:
                self.current_charge.dynamic_price_valid = False
                self.current_charge.dynamic_price_failure_reason = "home_assistant_restart"
                await self.storage.save_current_charge(self.current_charge.to_dict())
        self._subscribe_external_meter()
        self._subscribe_dynamic_price()

        entities = [
            e for e in (
                self.config.get("ignition"),
                self.config.get("odometer"),
                self.config.get("tracker"),
                self._fordpass_gps_sensor_entity,
                self.config.get("soc"),
                self.config.get("charging"),
                self.plug_entity,
                self.last_charge_entity,
            ) if e
        ]

        self.remove_listener = async_track_state_change_event(
            self.hass, entities, self._state_changed
        )

        self.vehicle_state = self._read_vehicle_state()
        self.last_plug_connected = self._normalize_plug_connected(
            self.vehicle_state.get("plug_status")
        )
        self._evaluate_vehicle_source_health()

        if self.last_charge_entity:
            last_charge = self.hass.states.get(self.last_charge_entity)
            self.last_charge_snapshot = self._last_charge_to_snapshot(
                last_charge
            )
            self.last_charge_signature = self._last_charge_to_signature(
                last_charge
            )

        # Repair one stale archived session if its embedded FordPass dataset
        # proves that the local end data was accidentally extended. Then
        # recover a very recent FordPass Last Charge that is not represented
        # in SQLite (for example after a stale current_charge blocked start).
        await self._async_reconcile_last_charge_archive()

        # Resume a pending completed charging session from recovery. The
        # timeout is measured from the recorded charge end time, so a Home
        # Assistant restart cannot restart the full waiting period or leave
        # current_charge.json pending indefinitely.
        if (
            self.current_charge is not None
            and self.current_charge.fordpass_pending
            and self.current_charge.end_time
        ):
            self._resume_pending_charge_from_recovery()

        # If Home Assistant was offline during the physical unplug, the plug
        # state can already be DISCONNECTED when this coordinator starts and no
        # future state edge is guaranteed. Close that recovered local session
        # immediately. Pending Ford Last Charge reconciliation has its own
        # recovery path above and must not be started twice.
        if (
            self.current_charge is not None
            and self.plug_entity
            and self.last_plug_connected is False
            and not self.current_charge.fordpass_pending
        ):
            _LOGGER.info(
                "Recovered charging session %s while EV plug is already "
                "disconnected; finalizing it",
                self.current_charge.charge_id,
            )
            await self.finish_charge()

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

    async def async_shutdown(self) -> None:
        """Stop listeners, timers and pending coordinator work."""

        if self.remove_listener is not None:
            self.remove_listener()
            self.remove_listener = None
        self._unsubscribe_external_meter()
        self._unsubscribe_dynamic_price()

        if self.smart_trip_timer is not None:
            self.smart_trip_timer.cancel()
            self.smart_trip_timer = None

        self._cancel_last_charge_timer()
        self._cancel_last_charge_timeout_timer()
        self._cancel_charge_start_soc_recheck()
        self._cancel_vehicle_source_health_timer()

        if self._publish_handle is not None:
            self._publish_handle.cancel()
            self._publish_handle = None
        self._pending_publish_data = None

        self._gps_update_event.set()

        _LOGGER.debug("Ford Triplog coordinator shut down")

    def _effective_plug_connected(self, current: bool | None) -> bool | None:
        """Return current plug state, retaining the last valid state on gaps."""
        return current if current is not None else self.last_plug_connected

    def _mark_plug_session_paused(self, charge: Charge, state: dict[str, Any]) -> bool:
        """Keep physical plug session open and persist STOPPED/COMPLETED pause."""
        if charge.pause_started_at is not None:
            return False
        # Ford can publish its final counter with the STOPPED transition.
        reading = optional_float(state.get("charger_energy_output_kwh"))
        previous = optional_float(charge.charger_energy_output_kwh)
        if reading is not None and reading >= 0 and (
            previous is None or reading >= previous
        ):
            charge.charger_energy_output_kwh = reading
            charge.energy_added_kwh_charging_status = round(
                charge.charging_energy_accumulated_kwh + reading, 2
            )
        charge.pause_count += 1
        charge.pause_started_at = dt_util.now().isoformat()
        _LOGGER.info(
            "Plug session paused: charge=%s pauses=%s segment_kwh=%s",
            charge.charge_id, charge.pause_count, charge.charger_energy_output_kwh,
        )
        return True

    def _prepare_plug_session_resume(self, charge: Charge) -> bool:
        """Resume the same plug session; detect Ford counter reset on next reading."""
        if charge.pause_started_at is None and charge.completion_time is None:
            return False
        if charge.pause_started_at is not None:
            started = self._parse_fordpass_datetime(charge.pause_started_at)
            if started is not None:
                charge.pause_duration_seconds += max(
                    0.0, (dt_util.now() - started).total_seconds()
                )
            charge.pause_started_at = None
        charge.charging_resume_count += 1
        # Do not commit previous kWh yet: Ford sometimes continues the old
        # counter instead of resetting it. Compare with first fresh reading.
        charge.charging_resume_pending = True
        charge.completion_time = None
        charge.completion_soc = None
        charge.last_live_charging_status = None
        charge.last_live_charging_updated_at = None
        _LOGGER.info(
            "Plug session resumed: charge=%s resumes=%s previous_counter=%s",
            charge.charge_id, charge.charging_resume_count,
            charge.charger_energy_output_kwh,
        )
        return True

    def _read_vehicle_state(self):
        data = {}

        for key in (
            "ignition",
            "odometer",
            "soc",
            "charging",
            CONF_PLUG_STATUS,
            CONF_LAST_CHARGE,
        ):
            entity_id = self.config.get(key)
            st = self.hass.states.get(entity_id) if entity_id else None
            data[key] = st.state if st else None

        charging_entity_id = self.config.get("charging")
        charging_entity = (
            self.hass.states.get(charging_entity_id)
            if charging_entity_id
            else None
        )
        charging_attributes = (
            dict(charging_entity.attributes)
            if charging_entity is not None
            else {}
        )

        data["charging_type"] = self._normalize_charging_type(
            self._charging_attribute(
                charging_attributes,
                "ChargingType",
                "chargerType",
            )
        )
        data["charging_soc"] = optional_float(
            self._charging_attribute(
                charging_attributes,
                "StateOfCharge",
                "soc",
            )
        )
        data["charger_energy_output_kwh"] = optional_float(
            self._charging_attribute(
                charging_attributes,
                "ChargerEnergyOutput",
                "energyConsumed",
            )
        )
        data["charging_updated_at"] = (
            charging_entity.last_updated.isoformat()
            if charging_entity is not None
            else None
        )

        tracker_entity_id = self.config.get("tracker")
        tracker = (
            self.hass.states.get(tracker_entity_id)
            if tracker_entity_id
            else None
        )
        data["latitude"] = tracker.attributes.get("latitude") if tracker else None
        data["longitude"] = tracker.attributes.get("longitude") if tracker else None

        # HA last_updated is the observation time, not the OEM sampling time.
        # Pair GPS JSON timestamps only with matching VIN tracker coordinates.
        gps_timestamp = tracker.last_updated.isoformat() if tracker else None
        gps_source = "ha_last_updated"
        if tracker is not None and self._fordpass_gps_sensor_entity:
            gps_sensor = self.hass.states.get(self._fordpass_gps_sensor_entity)
            if gps_sensor is not None:
                sensor_attrs = (
                    dict(gps_sensor.attributes)
                    if gps_sensor.state not in ("unavailable", "unknown")
                    else {}
                )
                oem_time, gps_source = resolve_oem_gps_timestamp(
                    data["latitude"], data["longitude"], sensor_attrs,
                    dt_util.now(),
                )
                # If an existing sensor mismatches, do not fabricate fresh GPS
                # using HA last_updated. A missing sensor remains compatible.
                gps_timestamp = oem_time.isoformat() if oem_time else None
            else:
                gps_source = "ha_last_updated_sensor_absent"
        data["gps_updated_at"] = gps_timestamp
        data["gps_timestamp_source"] = gps_source
        return data




    async def _state_changed(self, event: Event):
        event_entity_id = event.data.get("entity_id")
        if event_entity_id in (
            self.config.get("tracker"), self._fordpass_gps_sensor_entity
        ):
            self._gps_update_event.set()

        self.vehicle_state = self._read_vehicle_state()
        self._evaluate_vehicle_source_health()

        ignition_raw = self.vehicle_state.get("ignition")
        ignition_state = str(ignition_raw or "").strip().lower()
        ignition_unknown = ignition_state in (
            "", "unknown", "unavailable", "unsupported", "none", "null"
        )
        ignition = (
            None
            if ignition_unknown
            else ignition_state in ("on", "true", "1", "running")
        )

        charging_raw = self.vehicle_state.get("charging")
        charging_state = str(charging_raw or "").strip().upper()
        charging_unknown = charging_state in (
            "", "UNKNOWN", "UNAVAILABLE", "UNSUPPORTED", "NONE", "NULL"
        )
        charging = (
            None
            if charging_unknown
            else charging_state == "IN_PROGRESS"
        )

        plug_raw = self.vehicle_state.get("plug_status")
        plug_connected = self._normalize_plug_connected(plug_raw)
        effective_plug_connected = self._effective_plug_connected(
            plug_connected
        )

        # Claim state transitions before awaiting any handler. Multiple watched
        # Home Assistant entities can update within a few milliseconds. If the
        # previous state were updated only after an await, a second callback
        # could observe the same edge and start/finish the same Trip twice.
        # Unknown/unavailable source states are not transitions.
        trip_started = ignition is True and not self.last_ignition
        trip_stopped = ignition is False and self.last_ignition

        # Capture the ignition-OFF position BEFORE any awaited charge/trip
        # handlers. Use the event timestamp, not the later Smart Trip timeout.
        if trip_stopped:
            self._capture_ignition_off_parking_position(
                self.vehicle_state, at=event.time_fired
            )
        elif (
            event_entity_id in (
                self.config.get("tracker"), self._fordpass_gps_sensor_entity
            )
            and ignition is False
            and not trip_started
        ):
            self._refresh_parked_position(self.vehicle_state)

        charge_started = charging is True and not self.last_charging
        charge_stopped = charging is False and self.last_charging
        plug_disconnected = bool(
            self.plug_entity
            and event_entity_id == self.plug_entity
            and plug_connected is False
            and self.current_charge is not None
        )

        # A second IN_PROGRESS edge while the cable is still connected is a
        # resume of the same physical plug session (for example cabin
        # preconditioning after the target SOC was reached). Commit the prior
        # transfer segment before its raw energy counter is replaced.
        if (
            charge_started
            and self.plug_entity
            and self.current_charge is not None
            and (
                self.current_charge.completion_time is not None
                or self.current_charge.pause_started_at is not None
            )
            and not self.waiting_for_last_charge
            and not self.current_charge.fordpass_pending
            and effective_plug_connected is True
        ):
            if self._prepare_plug_session_resume(self.current_charge):
                await self.storage.save_current_charge(
                    self.current_charge.to_dict()
                )

        # Preserve live and COMPLETED snapshots even while the plug-aware
        # lifecycle intentionally keeps current_charge open. This also captures
        # late ChargerEnergyOutput updates after the first COMPLETED edge.
        if self.current_charge is not None and charging_state == "IN_PROGRESS":
            if self._capture_live_charging_snapshot(
                self.current_charge,
                self.vehicle_state,
            ):
                await self.storage.save_current_charge(
                    self.current_charge.to_dict()
                )
        elif self.current_charge is not None and charging_state == "COMPLETED":
            changed = self._capture_charging_completion_snapshot(
                self.current_charge, self.vehicle_state,
            )
            if self.plug_entity and effective_plug_connected is True:
                changed = self._mark_plug_session_paused(
                    self.current_charge, self.vehicle_state
                ) or changed
            if changed:
                await self.storage.save_current_charge(
                    self.current_charge.to_dict()
                )

        if (
            self.last_charge_entity
            and event_entity_id == self.last_charge_entity
        ):
            self._handle_last_charge_state_change(
                event.data.get("new_state")
            )

        if ignition is not None:
            self.last_ignition = ignition
        else:
            _LOGGER.debug(
                "Ignoring unavailable ignition state for transition handling: %r",
                ignition_raw,
            )

        if charging is not None:
            self.last_charging = charging
        else:
            _LOGGER.debug(
                "Ignoring unavailable charging state for transition handling: %r",
                charging_raw,
            )

        if plug_connected is not None:
            self.last_plug_connected = plug_connected
        elif self.plug_entity and event_entity_id == self.plug_entity:
            _LOGGER.debug(
                "Ignoring unavailable plug state and retaining last valid state: %r",
                plug_raw,
            )

        # Trip handling
        if trip_started:
            await self.start_trip()
        elif trip_stopped:
            await self.finish_trip()

        # Charge handling. Without an auto-detected plug sensor (for example
        # JAC), the proven charging-state lifecycle remains unchanged. With a
        # Ford plug sensor, COMPLETED/READY only pauses energy transfer while
        # CONNECTED; an explicit DISCONNECTED closes the physical plug session.
        if plug_disconnected:
            _LOGGER.info(
                "EV plug disconnected; finalizing charging session %s",
                self.current_charge.charge_id if self.current_charge else "unknown",
            )
            await self.finish_charge()
        elif charge_started:
            if (
                self.plug_entity
                and self.current_charge is not None
                and not self.waiting_for_last_charge
                and not self.current_charge.fordpass_pending
            ):
                _LOGGER.debug(
                    "Charging IN_PROGRESS resumed with existing plug session %s",
                    self.current_charge.charge_id,
                )
            else:
                # Preserve the original start path. In particular, start_charge
                # finalizes a previous session that is still waiting for delayed
                # Ford Last Charge data before it creates the new session.
                await self.start_charge()
        elif charge_stopped:
            if self.plug_entity and effective_plug_connected is True:
                if self.current_charge is not None and self._mark_plug_session_paused(
                    self.current_charge, self.vehicle_state
                ):
                    await self.storage.save_current_charge(
                        self.current_charge.to_dict()
                    )
                _LOGGER.info(
                    "Charging transfer stopped while EV plug remains connected; "
                    "keeping session %s open (state=%s)",
                    self.current_charge.charge_id if self.current_charge else "unknown",
                    charging_state or "UNKNOWN",
                )
            elif not self.plug_entity:
                await self.finish_charge()
            else:
                _LOGGER.debug(
                    "Charging stopped with unknown plug status; keeping charge open"
                )

        self._schedule_coordinator_update(self.vehicle_state)

    async def _wait_for_stable_vehicle_state(
        self,
        *,
        minimum_odometer: float | None = None,
        timeout: int = STABLE_TIMEOUT,
    ):
        """Wait until the vehicle state is stable.

        For trip finalization, ``minimum_odometer`` can be used to keep
        waiting while a lagging source (notably FordPass) still exposes the
        trip's start odometer.  Once the odometer advances, the normal
        two-sample stabilization rule applies.
        """
        last = None
        stable = 0
        elapsed = 0
        minimum = optional_float(minimum_odometer)

        while elapsed < timeout:
            current = self._read_vehicle_state()

            key = (
                current.get("odometer"),
                current.get("soc"),
                current.get("latitude"),
                current.get("longitude"),
            )

            _LOGGER.debug("Vehicle state check %s", key)

            current_odometer = optional_float(current.get("odometer"))
            odometer_ready = (
                minimum is None
                or (
                    current_odometer is not None
                    and current_odometer > minimum
                )
            )

            if not odometer_ready:
                stable = 0
                last = None
                _LOGGER.debug(
                    "Waiting for trip-end odometer to advance beyond %s "
                    "(current=%s, elapsed=%ss/%ss)",
                    minimum,
                    current_odometer,
                    elapsed,
                    timeout,
                )
            else:
                if key == last:
                    stable += 1
                else:
                    stable = 0

                if stable >= 1:
                    _LOGGER.debug(
                        "Vehicle state stabilized after %ss",
                        elapsed,
                    )
                    return current

                last = key

            await asyncio.sleep(STABLE_INTERVAL)
            elapsed += STABLE_INTERVAL

        _LOGGER.warning(
            "Vehicle state timeout reached after %ss",
            timeout,
        )
        return self._read_vehicle_state()

    async def _get_address(self, state):
        return await self.geo.reverse_geocode(
            state.get("latitude"),
            state.get("longitude"),
        )

    @staticmethod
    def _distance_meters(
        latitude_1: float,
        longitude_1: float,
        latitude_2: float,
        longitude_2: float,
    ) -> float:
        """Return the distance between two coordinates in meters."""
        earth_radius_m = 6_371_000

        lat_1 = math.radians(latitude_1)
        lat_2 = math.radians(latitude_2)
        delta_lat = math.radians(latitude_2 - latitude_1)
        delta_lon = math.radians(longitude_2 - longitude_1)

        value = (
            math.sin(delta_lat / 2) ** 2
            + math.cos(lat_1)
            * math.cos(lat_2)
            * math.sin(delta_lon / 2) ** 2
        )

        return earth_radius_m * 2 * math.atan2(
            math.sqrt(value),
            math.sqrt(1 - value),
        )

    @staticmethod
    def _normalized_datetime(value: Any) -> datetime | None:
        """Return one timezone-aware datetime when possible."""

        if isinstance(value, datetime):
            parsed = value
        else:
            parsed = dt_util.parse_datetime(str(value or ""))

        if parsed is None:
            return None

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_util.UTC)

        return parsed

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

    async def start_trip(self):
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
                self.route_tracker.get_recent_points(end_state=state, end_time=end_time)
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

    async def _finalize_trip(self, state):
        """Finalize and save trip."""

        if not self.current_trip:
            return

        trip_obj = self.current_trip
        trip = trip_obj.to_dict()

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
            if not (-60 <= vehicle_age <= 180):
                vehicle_valid = False
                _LOGGER.info(
                    "Trip-end vehicle GPS is stale/unconfirmed: age=%.0fs",
                    vehicle_age,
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

            _LOGGER.warning(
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

        # Preserve the ignition-off snapshot as the final fallback rather
        # than deliberately clearing a location that may still be useful.
        _LOGGER.info(
            "Trip-end GPS selection: no newer valid vehicle or route GPS; "
            "keeping ignition-off snapshot"
        )
        return end_state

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

            # After the existing Smart Trip timeout and FordPass GPS wait,
            # reconcile the saved parking fix for the NEXT trip. A fresh,
            # plausible vehicle position wins; if REST is still stale, a
            # validated last Route Tracker point may be used as a fallback.
            # No post-OFF phone movement is accepted by the parking helper.
            recent_route_points = (
                self.route_tracker.get_recent_points(
                    end_state=parking_end_state,
                    end_time=self._normalized_datetime(parking_end_state.get("end_time")),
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

            await self._finalize_trip(end_state)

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

