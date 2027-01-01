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
from datetime import datetime
from typing import Any

from homeassistant.core import Event, HomeAssistant, State
from homeassistant.components import persistent_notification
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .geo import FordTriplogGeo
from .history import FordTriplogHistory
from .storage import FordTriplogStorage
from .trip import Trip
from .trip_climate import TripClimateTracker, detect_remote_start_entities
from .charge import Charge
from .utils import optional_float
from .fordpass_gps_timestamp import (
    gps_sensor_entity_id,
    resolve_oem_gps_timestamp,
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
    CONF_SMART_TRIP,
    CONF_SMART_TRIP_TIMEOUT,
    CONF_BATTERY_CAPACITY,
    CONF_VEHICLE_ID,
    DEFAULT_BATTERY_CAPACITY_KWH,
    CONF_IGNITION,
    CONF_ODOMETER,
    CONF_TRACKER,
    CONF_SOC,
    CONF_CHARGING,
    CONF_PLUG_STATUS,
    CONF_OUTSIDE_TEMPERATURE,
    CONF_OUTSIDE_TEMPERATURE_OPEN_METEO,
    CONF_JOURNEY_HOME_ZONE,
    CONF_CHARGE_LOG,
    CONF_CHARGE_POWER,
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
from .coordinator_charge_log import ChargeLogMixin
from .coordinator_charge_power import ChargePowerMixin
from .coordinator_charge_meters import ChargeMeterMixin
from .coordinator_charge_session import ChargeSessionMixin

from .coordinator_parking import ParkingPositionMixin
from .coordinator_trip_start import TripStartMixin
from .coordinator_trip_end import TripEndMixin
from .coordinator_smart_trip import SmartTripMixin

_LOGGER = logging.getLogger(__name__)

STABLE_INTERVAL = 2
STABLE_TIMEOUT = 20

# The MEB battery-management system can revise SOC shortly after charging
# actually begins. AC can safely use a later value after two minutes because
# little real energy has entered the battery. DC is sampled much earlier and
# retained as a comparison candidate because real SOC rises quickly.

# A vehicle tracker can legitimately expose a GPS fix older than 60 seconds
# while a driver enters, buckles up or configures navigation. A single fresh
# auxiliary route point is NOT proof of the ignition-ON parking location.
# Persist an ignition-OFF parking anchor and only correct a stale start if two
# independent fresh sources agree before the car can plausibly have moved.
TRIP_START_GPS_STALE_SECONDS = 60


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
    ChargeLogMixin,
    ChargePowerMixin,
    ChargingSiteMixin,
    LastChargeMixin,
    ChargeMeterMixin,
    ChargeSessionMixin,
    ParkingPositionMixin,
    TripStartMixin,
    TripEndMixin,
    SmartTripMixin,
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

        # Without Smart Trip every ignition-off ends the trip: the pause is
        # finalized right away. Entries without the switch keep merging.
        self.smart_trip_timeout = (
            int(config.get(CONF_SMART_TRIP_TIMEOUT, SMART_TRIP_TIMEOUT))
            if config.get(CONF_SMART_TRIP, True)
            else 0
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

        # 2.9: outside temperature and preconditioning per trip.
        self.climate_tracker: TripClimateTracker | None = None

        # FordPass 'Last Charge' sensor (Version 1.5 preparation).
        self.last_charge_entity: str | None = config.get(CONF_LAST_CHARGE)
        self.last_charge_snapshot: dict[str, Any] | None = None
        self.last_charge_signature: str | None = None

        # FordPass charge log (auto-detected): last sessions with stable IDs.
        self.charge_log_entity: str | None = config.get(CONF_CHARGE_LOG)
        self.charge_log_signature: str | None = None

        # FordPass charging power (auto-detected): recorded as a curve.
        self._init_charge_power(config.get(CONF_CHARGE_POWER))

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
        # Ignition ON while plugged in (heating at a charger) is no trip; the
        # trip starts when the cable is removed or the vehicle moves.
        self._trip_start_waiting_for_unplug = False
        self._trip_start_waiting_odometer: float | None = None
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
        self.notify_vehicle_data_updated()

    def notify_vehicle_data_updated(self) -> None:
        """Tell the shared sensors that stored data of this vehicle changed."""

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
        database = getattr(self.storage, "database", None)
        if database is not None and hasattr(database, "set_statistics_capacity"):
            await database.set_statistics_capacity(self.battery_capacity)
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
                self.charge_log_entity,
            ) if e
        ]

        self.remove_listener = async_track_state_change_event(
            self.hass, entities, self._state_changed
        )

        status_entity, countdown_entity = detect_remote_start_entities(
            self.hass, self.plug_entity or self.config.get("charging")
        )
        self.climate_tracker = TripClimateTracker(
            self.hass,
            temperature_entity=self.config.get(CONF_OUTSIDE_TEMPERATURE),
            use_open_meteo=bool(self.config.get(CONF_OUTSIDE_TEMPERATURE_OPEN_METEO)),
            session=async_get_clientsession(self.hass),
            plug_entity=self.plug_entity,
            remote_start_status_entity=status_entity,
            remote_start_countdown_entity=countdown_entity,
        )
        self.climate_tracker.async_start()
        _LOGGER.info(
            "Trip climate context: temperature=%s open_meteo=%s remote_start=%s countdown=%s",
            self.config.get(CONF_OUTSIDE_TEMPERATURE),
            bool(self.config.get(CONF_OUTSIDE_TEMPERATURE_OPEN_METEO)),
            status_entity, countdown_entity,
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

        # Link, correct or recover charges from the FordPass charge log. If the
        # FordPass entity is not available yet, its first state change runs
        # this again.
        if self.charge_log_entity:
            charge_log = self.hass.states.get(self.charge_log_entity)
            self.charge_log_signature = self._charge_log_signature(charge_log)
            await self._async_reconcile_charge_log_unlocked()

        # Restore the charging curve of an open charge and record power.
        await self._async_setup_charge_power()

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

    async def async_shutdown(self) -> None:
        """Stop listeners, timers and pending coordinator work."""

        if self.remove_listener is not None:
            self.remove_listener()
            self.remove_listener = None
        if self.climate_tracker is not None:
            self.climate_tracker.async_stop()
        self._shutdown_charge_power()
        if self.climate_tracker is not None:
            self.climate_tracker.async_stop()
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
        # A short top-up while preheating can end below the level the charge
        # had already reached (live 1.1.2027: 100 %, then 98 % at unplugging).
        reached = [
            value
            for value in (
                optional_float(charge.session_peak_soc),
                optional_float(charge.completion_soc),
            )
            if value is not None
        ]
        charge.session_peak_soc = max(reached, default=None)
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

        if (
            self.charge_log_entity
            and event_entity_id == self.charge_log_entity
        ):
            self._handle_charge_log_state_change(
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
            if self._trip_start_waiting_for_unplug:
                _LOGGER.info(
                    "Ignition OFF while plugged in; no trip was started"
                )
                self._clear_trip_start_waiting_for_unplug()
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

        # A trip deferred because the vehicle was plugged in starts once the
        # cable is removed (or, as a safeguard against a stuck plug sensor,
        # the odometer moves) while the ignition is still ON.
        if (
            self._trip_start_waiting_for_unplug
            and self.last_ignition
            and self.current_trip is None
        ):
            reason = self._trip_start_unplug_reason(self.vehicle_state)
            if reason:
                _LOGGER.info(
                    "Starting trip deferred while plugged in: %s", reason
                )
                self._clear_trip_start_waiting_for_unplug()
                # The vehicle moves: a stuck plug sensor must not hold it back.
                await self.start_trip(ignore_plug=True)

        self._schedule_coordinator_update(self.vehicle_state)

    def _vehicle_plugged_in(self) -> bool:
        """True while the cable is connected or energy is transferred.

        Reads the current states, not the last transitions: right after a
        restart no plug or charging event has been seen yet.
        """
        state = self._read_vehicle_state()
        if self.plug_entity:
            plugged = self._normalize_plug_connected(state.get(CONF_PLUG_STATUS))
            if plugged is None:
                plugged = self.last_plug_connected
            if plugged is True:
                return True
        charging = str(state.get("charging") or "").strip().upper()
        return charging == "IN_PROGRESS" or (
            charging in ("", "UNKNOWN", "UNAVAILABLE") and self.last_charging is True
        )

    def _clear_trip_start_waiting_for_unplug(self) -> None:
        self._trip_start_waiting_for_unplug = False
        self._trip_start_waiting_odometer = None

    def _trip_start_unplug_reason(self, state: dict) -> str | None:
        if not self._vehicle_plugged_in():
            return "unplugged" if self.plug_entity else "charging stopped"
        odometer = optional_float((state or {}).get("odometer"))
        start = self._trip_start_waiting_odometer
        if odometer is not None and start is not None and odometer > start:
            return f"odometer moved {start} -> {odometer}"
        return None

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

