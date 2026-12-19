"""Ford Triplog Home Assistant sensor platform."""

from __future__ import annotations

from typing import Any

from datetime import datetime, timedelta
import copy
import math
import re
import logging
import time

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    UnitOfEnergy,
    UnitOfLength,
    UnitOfSpeed,
    UnitOfTime,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.components.http.auth import async_sign_path
from .utils import (
    format_address,
    format_address_short,
    format_duration,
    format_datetime,
)
from .charging_duration import (
    charging_end_time,
    charging_duration_seconds,
    plug_duration_seconds,
)
from .icons import (
    ICON_TRIP_COUNT,
    ICON_DISTANCE,
    ICON_DURATION,
    ICON_DRIVING_TIME,
    ICON_SOC,
    ICON_START,
    ICON_DESTINATION,
    ICON_START_TIME,
    ICON_END_TIME,
)

from .const import (
    DOMAIN,
    VERSION,
    STORAGE_DIR,
    SIGNAL_LAST_JOURNEY_UPDATED,
    SIGNAL_LAST_TRIP_UPDATED,
    SIGNAL_VEHICLE_CONTEXT_UPDATED,
    SIGNAL_VEHICLE_LIST_UPDATED,
    VEHICLE_SOURCE_HEALTH_HEALTHY,
    VEHICLE_SOURCE_HEALTH_DEGRADED,
    VEHICLE_SOURCE_HEALTH_GRACE,
    VEHICLE_SOURCE_HEALTH_UNAVAILABLE,
    VEHICLE_SOURCE_HEALTH_UNKNOWN,
)
from .const import SIGNAL_CHARGE_DATA_UPDATED
from .dynamic_test_energy_sensor import FordTriplogDynamicTestEnergySensor
from .live_dynamic_pricing import dynamic_price_diagnostics

SIGNAL_LAST_ROUTE_UPDATED = "ford_triplog_last_route_updated"
from .journey_storage import FordTriplogJourneyStorage
from .route_storage import FordTriplogRouteStorage
from .route_history import async_build_route_feature_collection
from .coordinator_charge_power import downsample_charge_power
from .route_quality import geometry_coordinates, has_quality
from .route_matching import choose_display_geometry
from .journey import build_pause_id
from .charging_site_lookup import haversine_distance_m
from .vehicle_context import (
    CoordinatorVehicleRuntimeProxy,
    VehicleRuntimeProxy,
    iter_vehicle_runtimes,
    vehicle_display_name,
    get_selected_vehicle_id,
    get_vehicle_runtime,
    is_shared_entities_owner,
)

_LOGGER = logging.getLogger(__name__)


def _local_calendar_date(value: Any) -> str | None:
    """Return a timestamp as Home Assistant local calendar date."""

    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
    return dt_util.as_local(parsed).date().isoformat()


def _interval_seconds(start: Any, end: Any) -> int:
    """Return a non-negative duration between two timestamps."""

    if not start or not end:
        return 0
    try:
        start_dt = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return 0
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
    if end_dt.tzinfo is None:
        end_dt = end_dt.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
    return max(0, int((end_dt - start_dt).total_seconds()))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up sensors."""

    data = hass.data[DOMAIN][entry.entry_id]

    # Shared dashboard entity ownership is independent of database vehicle ID.
    # Only the selected owner ConfigEntry creates fixed-unique-ID entities.
    try:
        vehicle_id = int(data.get("vehicle_id") or 1)
    except (TypeError, ValueError):
        vehicle_id = 1
    if not is_shared_entities_owner(hass, entry.entry_id):
        _LOGGER.debug(
            "Skipping shared Ford Triplog sensors for non-owner entry %s (vehicle %s)",
            entry.entry_id, vehicle_id,
        )
        return

    coordinator = CoordinatorVehicleRuntimeProxy(hass, entry.entry_id)
    history = VehicleRuntimeProxy(hass, "history", entry.entry_id)
    storage = VehicleRuntimeProxy(hass, "storage", entry.entry_id)
    database = VehicleRuntimeProxy(hass, "database", entry.entry_id)
    read_backend = "sqlite"
    journey_storage = VehicleRuntimeProxy(hass, "journey_storage", entry.entry_id)
    route_storage = VehicleRuntimeProxy(hass, "route_storage", entry.entry_id)
    charge_manager = VehicleRuntimeProxy(hass, "charge_manager", entry.entry_id)
    receipt_storage = VehicleRuntimeProxy(hass, "receipt_storage", entry.entry_id)

    translations = await async_get_translations(
        hass,
        hass.config.language,
        "common",
        {DOMAIN},
    )

    common_translations = {
        "today": translations.get(
            f"component.{DOMAIN}.common.today",
            "Today",
        ),
        "yesterday": translations.get(
            f"component.{DOMAIN}.common.yesterday",
            "Yesterday",
        ),
        "unknown": translations.get(
            f"component.{DOMAIN}.common.unknown",
            "Unknown",
        ),
        "no_gps_data": translations.get(
            f"component.{DOMAIN}.common.no_gps_data",
            "No GPS data available",
        ),
        "charging_site_home": translations.get(
            f"component.{DOMAIN}.common.charging_site_home",
            "Home",
        ),
    }

    # Keep the insurance entity stable across the dev31/dev32 naming experiments.
    # dev31 used ``ford_triplog_vehicle_insurance`` while dev32 accidentally
    # introduced a second unique ID.  Reclaim the original registry entry,
    # remove the duplicate, and give the surviving entity its intended ID.
    registry = er.async_get(hass)
    insurance_unique_id = "ford_triplog_vehicle_insurance"
    duplicate_unique_id = "ford_triplog_insurance_tco"
    wanted_entity_id = "sensor.garage_ford_triplog_versicherung_tco"

    duplicate_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, duplicate_unique_id
    )
    if duplicate_entity_id is not None:
        registry.async_remove(duplicate_entity_id)

    insurance_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, insurance_unique_id
    )
    if insurance_entity_id is not None and insurance_entity_id != wanted_entity_id:
        existing_target = registry.async_get(wanted_entity_id)
        if existing_target is None:
            registry.async_update_entity(
                insurance_entity_id, new_entity_id=wanted_entity_id
            )

    async_add_entities(
        [
            # Simulator-only HA entity for testing dynamic tariffs without a physical meter.
            FordTriplogDynamicTestEnergySensor(hass, storage.database.db_path),
            FordTriplogVehicleSourceStatusSensor(coordinator),
            FordTriplogVehicleDetailsSensor(hass),
            FordTriplogInsuranceTCOSensor(hass),
            FordTriplogRoadTaxTCOSensor(hass),
            FordTriplogFinancingTCOSensor(hass),
            FordTriplogCostOverviewTCOSensor(hass),
            FordTriplogCostHistorySensor(hass),
            FordTriplogLastJourneySensor(
                storage,
                common_translations,
            ),
            FordTriplogLastJourneyOverviewSensor(
                coordinator,
                journey_storage,
                common_translations,
            ),
            FordTriplogLastRouteSensor(
                coordinator,
                route_storage,
            ),
            FordTriplogRouteHistorySensor(
                coordinator,
                route_storage,
                entry.entry_id,
            ),
            FordTriplogJourneyHistorySensor(
                coordinator,
                journey_storage,
                common_translations,
                entry.entry_id,
                receipt_storage,
            ),
            FordTriplogChargingHistorySensor(
                charge_manager,
                receipt_storage,
                entry.entry_id,
            ),

            FordTriplogLastStartAddressSensor(coordinator, history, common_translations),
            FordTriplogLastEndAddressSensor(coordinator, history, common_translations),
            FordTriplogLastStartTimeSensor(coordinator, history, common_translations),
            FordTriplogLastEndTimeSensor(coordinator, history, common_translations),
            FordTriplogLastDistanceSensor(coordinator, history, common_translations),
            FordTriplogLastConsumptionSensor(coordinator, history, common_translations),
            FordTriplogLastEfficiencySensor(coordinator, history, common_translations),
            FordTriplogLastAverageSpeedSensor(coordinator, history, common_translations),
            FordTriplogLastDurationFormattedSensor(coordinator, history, common_translations),
            FordTriplogLastDurationSensor(coordinator, history, common_translations),
            FordTriplogLastChargeSensor(coordinator, history, common_translations),
            FordTriplogLastChargeStartTimeSensor(coordinator, history, common_translations),
            FordTriplogLastChargeEndTimeSensor(coordinator, history, common_translations),
            FordTriplogLastChargeStartSocSensor(coordinator, history, common_translations),
            FordTriplogLastChargeEndSocSensor(coordinator, history, common_translations),
            FordTriplogLastChargeSocAddedSensor(coordinator, history, common_translations),
            FordTriplogLastChargeDurationSensor(coordinator, history, common_translations),
            FordTriplogLastChargeEnergySensor(coordinator, history, common_translations),
            FordTriplogLastChargeEnergyFordPassSensor(coordinator, history, common_translations),
            FordTriplogLastChargeEnergyCalculatedSensor(coordinator, history, common_translations),
            FordTriplogLastChargeEnergySourceSensor(coordinator, history, common_translations),
            FordTriplogLastChargeStartAddressSensor(coordinator, history, common_translations),
            FordTriplogLastChargingSiteSensor(coordinator, history, common_translations),
            FordTriplogLastTripStartSocSensor(coordinator, history, common_translations),
            FordTriplogLastTripEndSocSensor(coordinator, history, common_translations),
            FordTriplogLastTripSocUsedSensor(coordinator, history, common_translations),
            FordTriplogLastTripSocRecoveredSensor(coordinator, history, common_translations),
            FordTriplogLastTripRegeneratedEnergySensor(coordinator, history, common_translations),
            FordTriplogRecuperationStatisticsSensor(coordinator, history, common_translations),
            FordTriplogChargingMonthlyStatisticsSensor(coordinator, history, common_translations),
            FordTriplogEnergyHistorySensor(),
            FordTriplogDrivingMonthlyStatisticsSensor(
                coordinator, history, journey_storage, common_translations
            ),

            FordTriplogTopTripSensor(
                coordinator,
                history,
                database,
                read_backend,
                common_translations,
            ),
            FordTriplogTopJourneySensor(
                journey_storage,
                database,
                read_backend,
                common_translations,
            ),
            FordTriplogTopChargingSensor(
                coordinator,
                history,
                database,
                read_backend,
                common_translations,
            ),
            FordTriplogTopDaySensor(
                journey_storage,
                route_storage,
                database,
                read_backend,
                common_translations,
            ),
            FordTriplogTopLocationsSensor(
                coordinator,
                history,
                database,
                read_backend,
                common_translations,
            ),
            FordTriplogTopRoutesSensor(
                coordinator,
                history,
                database,
                read_backend,
                common_translations,
            ),
            FordTriplogDistanceSensor(coordinator, history, common_translations),
            FordTriplogTotalEnergySensor(coordinator, history, common_translations),
            FordTriplogAverageConsumptionSensor(coordinator, history, common_translations),
            FordTriplogDurationFormattedSensor(coordinator, history, common_translations),
            FordTriplogDurationSensor(coordinator, history, common_translations),
            FordTriplogTripCountSensor(
                coordinator,
                history,
                common_translations,
                read_backend,
            ),
            FordTriplogChargeCountSensor(coordinator, history, common_translations),
            FordTriplogAverageChargeSocAddedSensor(coordinator, history, common_translations),
            FordTriplogAverageChargeDurationSensor(coordinator, history, common_translations),
            FordTriplogAverageChargeStartSocSensor(coordinator, history, common_translations),
            FordTriplogAverageChargeEndSocSensor(coordinator, history, common_translations),
            FordTriplogAverageTripDistanceSensor(coordinator, history, common_translations),
            FordTriplogAverageTripDurationSensor(coordinator, history, common_translations),
            FordTriplogAverageTripEnergySensor(coordinator, history, common_translations),
            FordTriplogAverageTripSocUsedSensor(coordinator, history, common_translations),
            FordTriplogAverageTripConsumptionSensor(coordinator, history, common_translations),
        ]


    )


def _tco_currency(value: Any, fallback: str = "CHF") -> str:
    """Normalize a stored three-letter TCO currency code."""
    code = str(value or fallback).strip().upper()
    return code if len(code) == 3 and code.isalpha() else fallback


def _tco_month_unit(currency: str) -> str:
    return f"{currency}/month"


class FordTriplogInsuranceTCOSensor(SensorEntity):
    """Monthly insurance TCO for the currently selected vehicle."""

    _attr_has_entity_name = True
    _attr_name = "Versicherung TCO"
    # Keep the original dev31 unique ID so HA reuses the existing registry row.
    _attr_unique_id = "ford_triplog_vehicle_insurance"
    _attr_icon = "mdi:shield-car"
    _attr_native_unit_of_measurement = None
    _attr_should_poll = True

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass_ref = hass
        self._value: float | None = None
        self._attrs: dict[str, Any] = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_VEHICLE_CONTEXT_UPDATED, self._context_changed
        ))
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_VEHICLE_LIST_UPDATED, self._context_changed
        ))
        await self.async_update()

    @callback
    def _context_changed(self, *args: Any) -> None:
        self.hass.async_create_task(self._refresh())

    async def _refresh(self) -> None:
        await self.async_update()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        from pathlib import Path
        from .vehicle_insurance import FordTriplogVehicleInsuranceStorage

        vehicle_id = get_selected_vehicle_id(self.hass, fallback=1)
        if vehicle_id is None:
            self._value, self._attrs = None, {}
            self._attr_native_unit_of_measurement = None
            return

        store = FordTriplogVehicleInsuranceStorage(
            self.hass, Path(self.hass.config.path(".storage", STORAGE_DIR)), vehicle_id
        )
        rows = await store.async_load()
        today = dt_util.now().date().isoformat()
        active = [r for r in rows if str(r.get("valid_from") or "") <= today <= str(r.get("valid_to") or "")]
        if not active:
            self._value = None
            self._attr_native_unit_of_measurement = None
            self._attrs = {"vehicle_id": vehicle_id, "status": "no_active_policy"}
            return

        policy = max(active, key=lambda r: (str(r.get("valid_from") or ""), int(r.get("insurance_id") or 0)))
        try:
            annual = float(policy.get("period_premium") or 0)
        except (TypeError, ValueError):
            annual = 0.0
        self._value = round(annual / 12.0, 2)
        self._attr_native_unit_of_measurement = _tco_month_unit(_tco_currency(policy.get("currency")))
        self._attrs = {
            "vehicle_id": vehicle_id,
            "annual_premium": round(annual, 2),
            "currency": _tco_currency(policy.get("currency")),
            "provider": policy.get("provider"),
            "policy_number": policy.get("policy_number"),
            "valid_from": policy.get("valid_from"),
            "valid_to": policy.get("valid_to"),
            "payment_frequency": policy.get("payment_frequency"),
            "payment_amount": policy.get("payment_amount"),
            "first_payment_date": policy.get("first_payment_date"),
            "notes": policy.get("notes"),
        }

        # Insurance documents are stored vehicle-wide and typed as insurance_*.
        # Expose authenticated, short-lived viewer links for dashboard use.
        from .vehicle_document import FordTriplogVehicleDocumentStorage
        docs_store = FordTriplogVehicleDocumentStorage(self.hass)
        source_documents = await docs_store.async_list(vehicle_id)
        deduplicated: dict[tuple[str, str], dict[str, Any]] = {}
        for doc in source_documents:
            dtype = str(doc.get("document_type") or "")
            if not dtype.startswith("insurance_"):
                continue
            name = str(doc.get("original_filename") or doc.get("filename") or "")
            # async_list() is oldest -> newest, so later duplicates replace
            # earlier rows and the dashboard gets the newest valid document id.
            deduplicated[(dtype.casefold(), name.casefold())] = doc
        documents = []
        for doc in deduplicated.values():
            dtype = str(doc.get("document_type") or "")
            path = f"/api/ford_triplog/vehicle/{vehicle_id}/documents/{doc.get('document_id')}"
            documents.append({
                "document_id": doc.get("document_id"),
                "name": doc.get("original_filename") or doc.get("filename"),
                "type": dtype,
                "url": async_sign_path(self.hass, path, timedelta(minutes=30), use_content_user=True),
            })
        self._attrs["documents"] = documents

    @property
    def native_value(self):
        return self._value

    @property
    def extra_state_attributes(self):
        return self._attrs

    @property
    def available(self) -> bool:
        return self._value is not None

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogRoadTaxTCOSensor(SensorEntity):
    """Monthly road-tax TCO for the currently selected vehicle."""

    _attr_has_entity_name = True
    _attr_name = "Strassensteuer TCO"
    _attr_unique_id = "ford_triplog_vehicle_road_tax"
    _attr_icon = "mdi:car-cog"
    _attr_native_unit_of_measurement = None
    _attr_should_poll = True

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass_ref = hass
        self._value: float | None = None
        self._attrs: dict[str, Any] = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_VEHICLE_CONTEXT_UPDATED, self._context_changed
        ))
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_VEHICLE_LIST_UPDATED, self._context_changed
        ))
        await self.async_update()

    @callback
    def _context_changed(self, *args: Any) -> None:
        self.hass.async_create_task(self._refresh())

    async def _refresh(self) -> None:
        await self.async_update()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        from pathlib import Path
        from .vehicle_tax import FordTriplogVehicleTaxStorage

        vehicle_id = get_selected_vehicle_id(self.hass, fallback=1)
        if vehicle_id is None:
            self._value, self._attrs = None, {}
            self._attr_native_unit_of_measurement = None
            return
        store = FordTriplogVehicleTaxStorage(
            self.hass, Path(self.hass.config.path(".storage", STORAGE_DIR)), vehicle_id
        )
        rows = await store.async_load()
        today = dt_util.now().date().isoformat()
        active = [r for r in rows if str(r.get("valid_from") or "") <= today <= str(r.get("valid_to") or "")]
        if not active:
            self._value = None
            self._attr_native_unit_of_measurement = None
            self._attrs = {"vehicle_id": vehicle_id, "status": "no_active_tax"}
            return
        tax = max(active, key=lambda r: (str(r.get("valid_from") or ""), int(r.get("tax_id") or 0)))
        try:
            annual = float(tax.get("annual_tax") or 0)
        except (TypeError, ValueError):
            annual = 0.0
        self._value = round(annual / 12.0, 2)
        self._attr_native_unit_of_measurement = _tco_month_unit(_tco_currency(tax.get("currency")))
        self._attrs = {
            "vehicle_id": vehicle_id,
            "annual_tax": round(annual, 2),
            "currency": _tco_currency(tax.get("currency")),
            "authority": tax.get("authority"),
            "valid_from": tax.get("valid_from"),
            "valid_to": tax.get("valid_to"),
            "notes": tax.get("notes"),
        }

        # Expose road-tax documents when present in the vehicle document store.
        # The current UI does not require a tax document, so an empty list is a
        # valid and useful dashboard contract.
        from .vehicle_document import FordTriplogVehicleDocumentStorage
        docs_store = FordTriplogVehicleDocumentStorage(self.hass)
        documents = []
        seen_documents: set[tuple[str, str]] = set()
        for doc in await docs_store.async_list(vehicle_id):
            dtype = str(doc.get("document_type") or "")
            if not (dtype.startswith("tax_") or dtype.startswith("road_tax_")):
                continue
            name = str(doc.get("original_filename") or doc.get("filename") or "")
            key = (dtype.casefold(), name.casefold())
            if key in seen_documents:
                continue
            seen_documents.add(key)
            path = f"/api/ford_triplog/vehicle/{vehicle_id}/documents/{doc.get('document_id')}"
            documents.append({
                "document_id": doc.get("document_id"),
                "name": doc.get("original_filename") or doc.get("filename"),
                "type": dtype,
                "url": async_sign_path(self.hass, path, timedelta(minutes=30), use_content_user=True),
            })
        self._attrs["documents"] = documents

    @property
    def native_value(self):
        return self._value

    @property
    def extra_state_attributes(self):
        return self._attrs

    @property
    def available(self) -> bool:
        return self._value is not None

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }



class FordTriplogFinancingTCOSensor(SensorEntity):
    """Smoothed monthly financing TCO for the selected vehicle."""
    _attr_has_entity_name = True
    _attr_translation_key = "financing_tco"
    _attr_unique_id = "ford_triplog_financing_tco"
    _attr_icon = "mdi:cash-sync"
    _attr_native_unit_of_measurement = None
    _attr_should_poll = True

    def __init__(self, hass: HomeAssistant) -> None:
        self._value = None; self._attrs = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_VEHICLE_CONTEXT_UPDATED, self._changed))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_VEHICLE_LIST_UPDATED, self._changed))
        await self.async_update()

    @callback
    def _changed(self, *_args): self.hass.async_create_task(self._refresh())
    async def _refresh(self): await self.async_update(); self.async_write_ha_state()

    async def async_update(self) -> None:
        from pathlib import Path
        from .vehicle_financing import FordTriplogVehicleFinancingStorage, leasing_tco_for_month
        vid=get_selected_vehicle_id(self.hass, fallback=1)
        if vid is None:
            self._value=None; self._attrs={}
            self._attr_native_unit_of_measurement=None
            return
        rows=await FordTriplogVehicleFinancingStorage(self.hass, Path(self.hass.config.path('.storage', STORAGE_DIR)), vid).async_load()
        now=dt_util.now(); total=0.0; active=[]; currencies=set()
        for row in rows:
            try: value=leasing_tco_for_month(row, now.year, now.month)
            except (ValueError, TypeError, KeyError): value=0.0
            if value:
                currencies.add(_tco_currency(row.get("currency")))
                total += value
                financing_id = row.get('financing_id')
                contract = {
                    'financing_id': financing_id,
                    'provider': row.get('provider'),
                    'type': row.get('financing_type'),
                    'monthly_tco': round(value, 2),
                    'currency': _tco_currency(row.get('currency')),
                    'start_date': row.get('start_date'),
                    'end_date': row.get('end_date'),
                    'term_months': row.get('term_months'),
                    'first_payment': row.get('first_payment'),
                    'regular_payment': row.get('regular_payment'),
                    'residual_value': row.get('residual_value'),
                    'documents': [],
                }
                if financing_id is not None:
                    from .financing_document import FordTriplogFinancingDocumentStorage
                    doc_store = FordTriplogFinancingDocumentStorage(self.hass)
                    if row.get('document_filename'):
                        path = f"/api/ford_triplog/financing/{int(financing_id)}/documents/main"
                        contract['documents'].append({
                            'document_id': 'main',
                            'name': row.get('document_original_name') or 'Vertrag',
                            'type': 'contract',
                            'url': async_sign_path(self.hass, path, timedelta(minutes=30), use_content_user=True),
                        })
                    for doc in await doc_store.async_list_for_financing(int(financing_id)):
                        path = f"/api/ford_triplog/financing/{int(financing_id)}/documents/{doc.get('document_id')}"
                        contract['documents'].append({
                            'document_id': doc.get('document_id'),
                            'name': doc.get('original_filename') or doc.get('filename'),
                            'type': 'attachment',
                            'url': async_sign_path(self.hass, path, timedelta(minutes=30), use_content_user=True),
                        })
                active.append(contract)
        currency = next(iter(currencies)) if len(currencies) == 1 else None
        self._value=round(total,2) if active and currency else None
        self._attr_native_unit_of_measurement = _tco_month_unit(currency) if currency else None
        self._attrs={'vehicle_id':vid,'month':now.strftime('%Y-%m'),'currency':currency,
                     'contracts':active, 'mixed_currencies': sorted(currencies) if len(currencies)>1 else []}
    @property
    def native_value(self): return self._value
    @property
    def extra_state_attributes(self): return self._attrs
    @property
    def available(self): return self._value is not None
    @property
    def device_info(self): return {'identifiers':{(DOMAIN,'ford_triplog')},'name':'Ford Triplog','manufacturer':'Ford','model':'Triplog','sw_version':VERSION}


class FordTriplogCostHistorySensor(SensorEntity):
    """Individual vehicle expenses, newest first, including receipt links."""

    _attr_has_entity_name = True
    _attr_name = "Kostenhistorie"
    _attr_unique_id = "ford_triplog_cost_history"
    _attr_icon = "mdi:receipt-text-clock"
    _attr_should_poll = True
    _unrecorded_attributes = frozenset({"entries"})

    def __init__(self, hass: HomeAssistant) -> None:
        self._value = 0
        self._attrs: dict[str, Any] = {}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_VEHICLE_CONTEXT_UPDATED, self._changed))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_VEHICLE_LIST_UPDATED, self._changed))
        await self.async_update()

    @callback
    def _changed(self, *_args: Any) -> None:
        self.hass.async_create_task(self._refresh())

    async def _refresh(self) -> None:
        await self.async_update()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        from pathlib import Path
        from .vehicle_expense import FordTriplogVehicleExpenseStorage
        from .vehicle_document import FordTriplogVehicleDocumentStorage

        vid = get_selected_vehicle_id(self.hass, fallback=1)
        if vid is None:
            self._value = 0
            self._attrs = {}
            return

        store = FordTriplogVehicleExpenseStorage(
            self.hass, Path(self.hass.config.path('.storage', STORAGE_DIR)), vid
        )
        rows = await store.async_load()
        docs_store = FordTriplogVehicleDocumentStorage(self.hass)
        all_docs = await docs_store.async_list(vid)
        docs_by_expense: dict[int, list[dict[str, Any]]] = {}
        for doc in all_docs:
            dtype = str(doc.get('document_type') or '')
            if not dtype.startswith('expense_'):
                continue
            try:
                expense_id = int(dtype.split('_', 1)[1])
            except (ValueError, IndexError):
                continue
            path = f"/api/ford_triplog/vehicle/{vid}/documents/{doc.get('document_id')}"
            docs_by_expense.setdefault(expense_id, []).append({
                'document_id': doc.get('document_id'),
                'name': doc.get('original_filename') or doc.get('filename'),
                'url': async_sign_path(self.hass, path, timedelta(minutes=30), use_content_user=True),
            })

        entries = []
        for row in rows:
            expense_id = int(row.get('expense_id') or 0)
            sort_date = (
                row.get('expense_date')
                or row.get('valid_from')
                or (f"{int(row['expense_year']):04d}-01-01" if row.get('expense_year') else '')
            )
            entries.append({
                'expense_id': expense_id,
                'date': row.get('expense_date'),
                'year': row.get('expense_year'),
                'valid_from': row.get('valid_from'),
                'valid_to': row.get('valid_to'),
                'expense_group': row.get('expense_group'),
                'category': row.get('category'),
                'description': row.get('description'),
                'amount': round(float(row.get('amount') or 0), 2),
                'currency': row.get('currency') or 'CHF',
                'provider': row.get('provider'),
                'country': row.get('country'),
                'odometer_km': row.get('odometer_km'),
                'notes': row.get('notes'),
                'documents': docs_by_expense.get(expense_id, []),
                '_sort_date': sort_date,
            })
        entries.sort(key=lambda item: (str(item.get('_sort_date') or ''), int(item.get('expense_id') or 0)), reverse=True)
        for item in entries:
            item.pop('_sort_date', None)

        self._value = len(entries)
        self._attrs = {'vehicle_id': vid, 'entries': entries}

    @property
    def native_value(self):
        return self._value

    @property
    def extra_state_attributes(self):
        return self._attrs

    @property
    def device_info(self):
        return {'identifiers': {(DOMAIN, 'ford_triplog')}, 'name': 'Ford Triplog', 'manufacturer': 'Ford', 'model': 'Triplog', 'sw_version': VERSION}


class FordTriplogCostOverviewTCOSensor(SensorEntity):
    """TCO overview backed by the canonical SQLite monthly cost view."""
    _attr_has_entity_name = True
    _attr_translation_key = "cost_overview_tco"
    _attr_unique_id = "ford_triplog_cost_overview_tco"
    _attr_icon = "mdi:calculator-variant"
    _attr_native_unit_of_measurement = None
    _attr_should_poll = True
    _unrecorded_attributes = frozenset({"monthly_breakdown", "yearly_summary"})

    def __init__(self, hass: HomeAssistant) -> None:
        self._value=None; self._attrs={}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_VEHICLE_CONTEXT_UPDATED, self._changed))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_VEHICLE_LIST_UPDATED, self._changed))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_CHARGE_DATA_UPDATED, self._changed))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_LAST_TRIP_UPDATED, self._changed))
        await self.async_update()

    @callback
    def _changed(self,*_args): self.hass.async_create_task(self._refresh())
    async def _refresh(self): await self.async_update(); self.async_write_ha_state()

    @staticmethod
    def _month_key_offset(now: datetime, offset: int) -> str:
        idx=now.year*12+(now.month-1)+offset
        y,m0=divmod(idx,12)
        return f"{y:04d}-{m0+1:02d}"

    async def async_update(self) -> None:
        from pathlib import Path
        from .database import FordTriplogDatabase

        vid=get_selected_vehicle_id(self.hass, fallback=1)
        if vid is None:
            self._value=None; self._attrs={}; return

        now=dt_util.now()
        database=FordTriplogDatabase(
            self.hass,
            Path(self.hass.config.path('.storage', STORAGE_DIR)),
            vehicle_id=vid,
        )
        cost_rows=await database.load_vehicle_cost_monthly(vid)
        stored_currencies = await database.load_vehicle_tco_currencies(vid)
        costs_by_month={str(row['month']):row for row in cost_rows}

        registry=er.async_get(self.hass)
        charging_monthly={}; charging_yearly={}
        eid=registry.async_get_entity_id('sensor',DOMAIN,'ford_triplog_charging_monthly_statistics')
        if eid:
            st=self.hass.states.get(eid)
            if st:
                mb=st.attributes.get('monthly_breakdown') or {}
                ys=st.attributes.get('yearly_summary') or {}
                charging_monthly={str(k):float((v or {}).get('total_cost') or 0) for k,v in mb.items() if isinstance(v,dict)}
                charging_yearly={str(k):float((v or {}).get('total_cost') or 0) for k,v in ys.items() if isinstance(v,dict)}
                charge_currency = st.attributes.get('currency')
                if charge_currency and any(charging_monthly.values()):
                    stored_currencies.add(_tco_currency(charge_currency))
                if st.attributes.get('month'):
                    charging_monthly[str(st.attributes['month'])]=float(st.attributes.get('total_cost_month') or 0)

        distance_monthly={}; distance_yearly={}
        driving_eid=registry.async_get_entity_id('sensor',DOMAIN,'ford_triplog_driving_monthly_statistics')
        if driving_eid:
            st=self.hass.states.get(driving_eid)
            if st:
                mb=st.attributes.get('monthly_breakdown') or {}
                ys=st.attributes.get('yearly_summary') or {}
                distance_monthly={str(k):float((v or {}).get('distance_km') or 0) for k,v in mb.items() if isinstance(v,dict)}
                distance_yearly={str(k):float((v or {}).get('distance_km') or 0) for k,v in ys.items() if isinstance(v,dict)}
                if st.attributes.get('month'):
                    distance_monthly[str(st.attributes['month'])]=float(st.attributes.get('distance_month_km') or st.state or 0)

        def serialize(row,charging,distance):
            financing=float((row or {}).get('financing') or 0)
            insurance=float((row or {}).get('insurance') or 0)
            road_tax=float((row or {}).get('road_tax') or 0)
            maintenance=float((row or {}).get('maintenance_repairs') or 0)
            toll=float((row or {}).get('tolls_vignettes') or 0)
            other=float((row or {}).get('other_costs') or 0)
            fixed=financing+insurance+road_tax
            variable=maintenance+toll+other+charging
            total=fixed+variable
            return {
                'financing':round(financing,2),'insurance':round(insurance,2),'road_tax':round(road_tax,2),
                'fixed_costs':round(fixed,2),'maintenance_repairs':round(maintenance,2),
                'tolls_vignettes':round(toll,2),'other_costs':round(other,2),
                'charging':round(charging,2),'variable_costs':round(variable,2),
                'total_costs':round(total,2),'distance_km':round(distance,1),
                'fixed_cost_per_km':round(fixed/distance,4) if distance>0 else None,
                'total_cost_per_km':round(total/distance,4) if distance>0 else None,
            }

        month_keys=[self._month_key_offset(now,o) for o in range(-11,1)]
        monthly=[]
        for key in month_keys:
            monthly.append({'month':key,**serialize(costs_by_month.get(key),charging_monthly.get(key,0.0),distance_monthly.get(key,0.0))})

        # Annual values are sums of the canonical monthly view rows. This keeps
        # current-month, 12-month and yearly TCO on exactly the same cost basis.
        by_year={}
        for row in cost_rows:
            year=str(row['year'])
            if int(year)>=now.year: continue
            bucket=by_year.setdefault(year,{'financing':0.0,'insurance':0.0,'road_tax':0.0,'maintenance_repairs':0.0,'tolls_vignettes':0.0,'other_costs':0.0})
            for key in bucket: bucket[key]+=float(row.get(key) or 0)

        years=sorted(set(by_year)|set(charging_yearly)|set(distance_yearly),reverse=True)
        yearly=[]
        for year in years:
            if int(year)>=now.year: continue
            yearly.append({'year':year,**serialize(by_year.get(year),charging_yearly.get(year,0.0),distance_yearly.get(year,0.0))})

        current=monthly[-1]
        # Never label an arithmetic sum of different currencies as CHF or EUR.
        # The canonical SQL view does not perform currency conversion.
        mixed = len(stored_currencies) > 1
        currency = (next(iter(stored_currencies)) if stored_currencies else
                    _tco_currency(getattr(self.hass.config, 'currency', None))) if not mixed else None
        self._value=None if mixed else current['total_costs']
        self._attr_native_unit_of_measurement = _tco_month_unit(currency) if currency else None
        self._attrs={'vehicle_id':vid,'month':current['month'],'currency':currency,
                     'mixed_currencies': sorted(stored_currencies) if mixed else [],
                     'status': 'mixed_currencies_no_conversion' if mixed else 'ok',
                     **{k:v for k,v in current.items() if k!='month'},
                     'monthly_breakdown':monthly,'yearly_summary':yearly,
                     'cost_source':'sqlite_view:v_vehicle_cost_monthly'}

    @property
    def native_value(self): return self._value
    @property
    def extra_state_attributes(self): return self._attrs
    @property
    def device_info(self): return {'identifiers':{(DOMAIN,'ford_triplog')},'name':'Ford Triplog','manufacturer':'Ford','model':'Triplog','sw_version':VERSION}


class FordTriplogVehicleDetailsSensor(SensorEntity):
    """Combined vehicle master-data and warranty sensor for the selected vehicle."""

    _attr_has_entity_name = True
    _attr_translation_key = "vehicle_details"
    _attr_unique_id = "ford_triplog_vehicle_details"
    _attr_icon = "mdi:car-info"
    _attr_should_poll = True

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass_ref = hass
        self._value: str | None = None
        self._attrs: dict[str, Any] = {}
        self._remove_odometer_listener = None
        self._watched_odometer_entity: str | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_VEHICLE_CONTEXT_UPDATED, self._context_changed
        ))
        self.async_on_remove(async_dispatcher_connect(
            self.hass, SIGNAL_VEHICLE_LIST_UPDATED, self._context_changed
        ))
        self.async_on_remove(self._remove_odometer_watch)
        self._bind_odometer_watch()
        await self.async_update()

    @callback
    def _remove_odometer_watch(self) -> None:
        if self._remove_odometer_listener is not None:
            self._remove_odometer_listener()
            self._remove_odometer_listener = None
        self._watched_odometer_entity = None

    @callback
    def _bind_odometer_watch(self) -> None:
        vehicle_id = get_selected_vehicle_id(self.hass, fallback=1)
        resolved = get_vehicle_runtime(self.hass, vehicle_id) if vehicle_id is not None else None
        runtime = resolved[1] if resolved else {}
        odometer_entity = (runtime.get("config") or {}).get("odometer")
        odometer_entity = str(odometer_entity) if odometer_entity else None
        if odometer_entity == self._watched_odometer_entity:
            return
        self._remove_odometer_watch()
        if odometer_entity:
            self._watched_odometer_entity = odometer_entity
            self._remove_odometer_listener = async_track_state_change_event(
                self.hass, [odometer_entity], self._odometer_changed
            )

    @callback
    def _odometer_changed(self, event) -> None:
        self.hass.async_create_task(self._refresh())

    @callback
    def _context_changed(self, *args: Any) -> None:
        self._bind_odometer_watch()
        self.hass.async_create_task(self._refresh())

    async def _refresh(self) -> None:
        await self.async_update()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        from .vehicle_document import FordTriplogVehicleDocumentStorage
        from .vehicle_warranty import FordTriplogVehicleWarrantyStorage, warranty_end_date, warranty_remaining_time

        vehicle_id = get_selected_vehicle_id(self.hass, fallback=1)
        if vehicle_id is None:
            self._value, self._attrs = None, {}
            return
        resolved = get_vehicle_runtime(self.hass, vehicle_id)
        runtime = resolved[1] if resolved else {}
        name = vehicle_display_name(self.hass, vehicle_id, runtime)
        details = await FordTriplogVehicleDocumentStorage(self.hass).async_get_details(vehicle_id) or {}
        warranties = await FordTriplogVehicleWarrantyStorage(self.hass).async_get(vehicle_id)

        config = runtime.get("config") or {}
        odometer_entity = config.get("odometer")
        odometer = None
        if odometer_entity:
            state = self.hass.states.get(str(odometer_entity))
            if state is not None and state.state not in ("unknown", "unavailable", ""):
                try:
                    odometer = float(str(state.state).replace("'", "").replace(" ", ""))
                except (TypeError, ValueError):
                    odometer = None
        if odometer is None:
            coordinator = runtime.get("coordinator")
            try:
                raw = (coordinator.data or {}).get("odometer") if coordinator is not None else None
                odometer = float(raw) if raw is not None else None
            except (TypeError, ValueError, AttributeError):
                odometer = None

        first_registration = details.get("first_registration")
        labels = {
            "vehicle": "Fahrzeuggarantie",
            "ev_components": "EV-Komponenten",
            "hv_battery": "HV-Batterie",
        }
        warranty_attrs: dict[str, Any] = {}
        for kind, label in labels.items():
            row = warranties.get(kind) or {}
            years = row.get("duration_years")
            km_limit = row.get("mileage_limit_km")
            remaining_km = None
            if km_limit is not None and odometer is not None:
                remaining_km = max(0, int(round(float(km_limit) - odometer)))
            valid_until = warranty_end_date(first_registration, years)
            remaining_time = warranty_remaining_time(valid_until, dt_util.now().date())
            warranty_attrs[kind] = {
                "name": label,
                "years": years,
                "km_limit": km_limit,
                "valid_until": valid_until,
                "remaining_km": remaining_km,
                **remaining_time,
            }

        self._value = name
        self._attrs = {
            "vehicle_id": vehicle_id,
            "make": details.get("make"),
            "model": details.get("model"),
            "registration_number": details.get("registration_number"),
            "vin": details.get("vin"),
            "first_registration": first_registration,
            "type_approval": details.get("type_approval"),
            "power_kw": details.get("power_kw"),
            "empty_weight_kg": details.get("empty_weight_kg"),
            "gross_weight_kg": details.get("gross_weight_kg"),
            "odometer_km": round(odometer, 1) if odometer is not None else None,
            "odometer_entity": odometer_entity,
            "warranties": warranty_attrs,
        }

    @property
    def native_value(self):
        return self._value

    @property
    def extra_state_attributes(self):
        return self._attrs

    @property
    def available(self) -> bool:
        return self._value is not None

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogVehicleSourceStatusSensor(SensorEntity):
    """Sensor exposing the detailed configured vehicle source health state."""

    _attr_has_entity_name = True
    _attr_translation_key = "vehicle_source_status"
    _attr_unique_id = "ford_triplog_vehicle_source_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [
        VEHICLE_SOURCE_HEALTH_HEALTHY,
        VEHICLE_SOURCE_HEALTH_DEGRADED,
        VEHICLE_SOURCE_HEALTH_GRACE,
        VEHICLE_SOURCE_HEALTH_UNAVAILABLE,
        VEHICLE_SOURCE_HEALTH_UNKNOWN,
    ]
    def __init__(self, coordinator) -> None:
        self.coordinator = coordinator

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            self.coordinator.async_add_listener(
                self._handle_coordinator_update
            )
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> str:
        return self.coordinator.vehicle_source_health

    @property
    def icon(self) -> str:
        """Return an icon matching the detailed vehicle-source health state."""
        return {
            VEHICLE_SOURCE_HEALTH_HEALTHY: "mdi:car-connected",
            VEHICLE_SOURCE_HEALTH_DEGRADED: "mdi:car-wrench",
            VEHICLE_SOURCE_HEALTH_GRACE: "mdi:timer-sand",
            VEHICLE_SOURCE_HEALTH_UNAVAILABLE: "mdi:car-off",
            VEHICLE_SOURCE_HEALTH_UNKNOWN: "mdi:help-circle",
        }.get(self.coordinator.vehicle_source_health, "mdi:help-circle")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        unavailable_since = self.coordinator.vehicle_source_unavailable_since
        return {
            "unavailable_since": (
                unavailable_since.isoformat()
                if unavailable_since is not None
                else None
            ),
            "grace_seconds": (
                self.coordinator.vehicle_source_unavailable_grace_seconds
            ),
            "unavailable_entities": list(
                self.coordinator.vehicle_source_unavailable_entities
            ),
        }

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    @property
    def device_info(self) -> dict[str, Any]:
        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
        }


class FordTriplogLastJourneySensor(SensorEntity):
    """Expose the last completed individual trip as 'Last Tour'."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "last_journey"
    _attr_unique_id = "ford_triplog_last_journey"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:map-marker-path"

    def __init__(
        self,
        storage,
        translations: dict[str, str],
    ) -> None:
        self.storage = storage
        self.translations = translations
        self._trip: dict[str, Any] | None = None
        self._attr_native_value = None

    async def async_added_to_hass(self) -> None:
        """Load state and subscribe to last-trip updates."""

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LAST_TRIP_UPDATED,
                self._handle_trip_update,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_VEHICLE_CONTEXT_UPDATED,
                self._handle_trip_update,
            )
        )
        await self._async_refresh()

    @callback
    def _handle_trip_update(self, *_args: Any) -> None:
        """Refresh immediately after a completed trip was stored."""

        self.hass.async_create_task(self._async_refresh_and_write())

    async def _async_refresh_and_write(self) -> None:
        """Refresh the sensor and write the new state."""

        await self._async_refresh()
        self.async_write_ha_state()

    async def _async_refresh(self) -> None:
        """Load the last completed individual trip."""

        self._trip = await self.storage.load_last_trip()

        if not self._trip:
            self._attr_native_value = None
            return

        end_time = self._trip.get("end_time")
        if not end_time:
            self._attr_native_value = None
            return

        try:
            timestamp = datetime.fromisoformat(str(end_time))
        except (TypeError, ValueError):
            self._attr_native_value = None
            return

        if timestamp.tzinfo is None:
            timestamp = timestamp.astimezone()

        self._attr_native_value = timestamp

    @property
    def available(self) -> bool:
        """Return whether trip data is available."""

        return self._trip is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return details of the last completed individual trip."""

        if not self._trip:
            return {"read_backend": "sqlite"}

        trip = self._trip
        end_time = str(trip.get("end_time") or "")
        return {
            "read_backend": "sqlite",
            "trip_id": trip.get("trip_id"),
            "date": end_time[:10] if len(end_time) >= 10 else None,
            "start_time": trip.get("start_time"),
            "end_time": trip.get("end_time"),
            "start_address": trip.get("start_address"),
            "end_address": trip.get("end_address"),
            "display_start_location": (
                trip.get("start_location")
                or trip.get("start_address")
            ),
            "display_end_location": (
                trip.get("end_location")
                or trip.get("end_address")
            ),
            "start_latitude": trip.get("start_latitude"),
            "start_longitude": trip.get("start_longitude"),
            "end_latitude": trip.get("end_latitude"),
            "end_longitude": trip.get("end_longitude"),
            "distance_km": trip.get("distance_km"),
            "duration_seconds": trip.get("duration_seconds"),
            "energy_used_kwh": trip.get("energy_used_kwh"),
            "consumption_kwh_100km": trip.get("consumption_kwh_100km"),
            "average_speed_kmh": trip.get("average_speed_kmh"),
            "start_soc": trip.get("start_soc"),
            "end_soc": trip.get("end_soc"),
            "soc_used": trip.get("soc_used"),
        }

    @property
    def device_info(self):
        """Return device information."""

        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogLastJourneyOverviewSensor(SensorEntity):
    """Expose a dashboard-ready overview of the last completed Journey."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "last_journey_overview"
    _attr_unique_id = "ford_triplog_last_journey_overview"
    _attr_icon = "mdi:map-clock-outline"

    def __init__(
        self,
        coordinator,
        storage: FordTriplogJourneyStorage | None,
        translations: dict[str, str],
    ) -> None:
        self.coordinator = coordinator
        self.storage = storage
        self.translations = translations
        self._journey = None
        self._attr_native_value = None
        self._attributes: dict[str, Any] = {}

    async def async_added_to_hass(self) -> None:
        """Load state and subscribe to Journey updates."""

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LAST_JOURNEY_UPDATED,
                self._handle_journey_update,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_VEHICLE_CONTEXT_UPDATED,
                self._handle_journey_update,
            )
        )
        await self._async_refresh()

    @callback
    def _handle_journey_update(self, *_args: Any) -> None:
        """Schedule a refresh after a Journey update."""

        self.hass.async_create_task(self._async_refresh_and_write())

    async def _async_refresh_and_write(self) -> None:
        """Refresh the sensor and write the new state."""

        await self._async_refresh()
        self.async_write_ha_state()

    @staticmethod
    def _parse_datetime(value: Any) -> datetime | None:
        """Parse one stored ISO timestamp."""

        if not value:
            return None

        try:
            return datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _seconds_between(start: Any, end: Any) -> int:
        """Return the non-negative duration between two timestamps."""

        start_dt = FordTriplogLastJourneyOverviewSensor._parse_datetime(start)
        end_dt = FordTriplogLastJourneyOverviewSensor._parse_datetime(end)

        if start_dt is None or end_dt is None:
            return 0

        return max(0, int((end_dt - start_dt).total_seconds()))

    @staticmethod
    def _format_duration_compact(seconds: Any) -> str:
        """Return a compact human-readable duration for the sensor state."""

        try:
            total_seconds = max(0, int(seconds or 0))
        except (TypeError, ValueError):
            total_seconds = 0

        hours, remainder = divmod(total_seconds, 3600)
        minutes = remainder // 60

        if hours:
            return f"{hours} h {minutes} min"

        return f"{minutes} min"

    @staticmethod
    def _format_clock(value: Any) -> str | None:
        """Return a compact local clock time."""

        timestamp = FordTriplogLastJourneyOverviewSensor._parse_datetime(value)
        if timestamp is None:
            return None

        return dt_util.as_local(timestamp).strftime("%H:%M")

    @staticmethod
    def _short_address(value: Any) -> str | None:
        """Return a compact address for dashboard output."""

        if value is None:
            return None

        if isinstance(value, str):
            value = value.strip()
            if not value:
                return None

            parts = [part.strip() for part in value.split(",") if part.strip()]
            return ", ".join(parts[:3]) if parts else value

        if isinstance(value, dict):
            formatted = format_address_short(value)
            return formatted or None

        return str(value)

    @staticmethod
    def _optional_number(value: Any, digits: int = 1) -> float | None:
        """Return a rounded number while preserving missing values."""

        if value is None:
            return None

        try:
            return round(float(value), digits)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _soc_used(start_soc: Any, end_soc: Any) -> float | None:
        """Return used SOC for one trip."""

        try:
            return round(float(start_soc) - float(end_soc), 1)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _soc_added(start_soc: Any, end_soc: Any) -> float | None:
        """Return added SOC for one charging session."""

        try:
            return round(float(end_soc) - float(start_soc), 1)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _consumption(distance_km: Any, energy_kwh: Any) -> float | None:
        """Return consumption in kWh/100 km."""

        try:
            distance = float(distance_km)
            energy = float(energy_kwh)
        except (TypeError, ValueError):
            return None

        if distance <= 0:
            return None

        return round((energy / distance) * 100, 1)

    def _resolve_ha_zone_name(
        self,
        latitude: Any,
        longitude: Any,
    ) -> str | None:
        """Return the closest matching Home Assistant zone name."""

        if latitude is None or longitude is None or self.hass is None:
            return None

        try:
            point_lat = float(latitude)
            point_lon = float(longitude)
        except (TypeError, ValueError):
            return None

        closest: tuple[float, str] | None = None
        for state in self.hass.states.async_all("zone"):
            try:
                zone_lat = float(state.attributes.get("latitude"))
                zone_lon = float(state.attributes.get("longitude"))
                zone_radius = max(0.0, float(state.attributes.get("radius", 100)))
                distance_m = haversine_distance_m(
                    point_lat,
                    point_lon,
                    zone_lat,
                    zone_lon,
                )
            except (TypeError, ValueError):
                continue

            if distance_m > zone_radius:
                continue

            if state.entity_id == "zone.home":
                zone_name = "Home"
            else:
                zone_name = str(
                    state.attributes.get("friendly_name")
                    or state.name
                    or state.entity_id.split(".", 1)[-1]
                ).strip()

            if not zone_name:
                continue

            if closest is None or distance_m < closest[0]:
                closest = (distance_m, zone_name)

        return closest[1] if closest else None

    def _resolve_known_location(
        self,
        *,
        latitude: Any,
        longitude: Any,
        existing_location: Any = None,
        address: Any = None,
        existing_source: Any = None,
    ) -> tuple[str | None, str | None, dict[str, Any] | None]:
        """Resolve display location using zone -> user place -> existing data."""

        zone_name = self._resolve_ha_zone_name(latitude, longitude)
        if zone_name:
            return zone_name, "ha_zone", None

        user_place_storage = getattr(
            self.coordinator, "user_place_storage", None
        )
        if user_place_storage is not None:
            place = user_place_storage.resolve_cached(latitude, longitude)
            if place and place.get("name"):
                return str(place["name"]), "user_place", place

        resolved = existing_location or self._short_address(address)
        return resolved, existing_source, None

    def _item_start_location(self, item: Any) -> str | None:
        """Return the resolved start location of an item."""

        if getattr(item, "item_type", None) == "trip":
            location, _source, _place = self._resolve_known_location(
                latitude=getattr(item, "start_latitude", None),
                longitude=getattr(item, "start_longitude", None),
                existing_location=getattr(item, "start_location", None),
                address=getattr(item, "start_address", None),
                existing_source=getattr(item, "start_location_source", None),
            )
            return location

        location, _source, _place = self._resolve_known_location(
            latitude=getattr(item, "latitude", None),
            longitude=getattr(item, "longitude", None),
            existing_location=getattr(item, "location", None),
            address=getattr(item, "address", None),
            existing_source=getattr(item, "location_source", None),
        )
        return location

    def _item_end_location(self, item: Any) -> str | None:
        """Return the resolved end location of an item."""

        if getattr(item, "item_type", None) == "trip":
            location, _source, _place = self._resolve_known_location(
                latitude=getattr(item, "end_latitude", None),
                longitude=getattr(item, "end_longitude", None),
                existing_location=getattr(item, "end_location", None),
                address=getattr(item, "end_address", None),
                existing_source=getattr(item, "end_location_source", None),
            )
            return location

        location, _source, _place = self._resolve_known_location(
            latitude=getattr(item, "latitude", None),
            longitude=getattr(item, "longitude", None),
            existing_location=getattr(item, "location", None),
            address=getattr(item, "address", None),
            existing_source=getattr(item, "location_source", None),
        )
        return location

    def _item_location_details(
        self,
        item: Any,
        *,
        endpoint: str | None = None,
    ) -> dict[str, Any]:
        """Return location details for one Journey item."""

        if getattr(item, "item_type", None) == "trip":
            prefix = endpoint or "end"
            latitude = getattr(item, f"{prefix}_latitude", None)
            longitude = getattr(item, f"{prefix}_longitude", None)
            address = getattr(item, f"{prefix}_address", None)
            existing_source = getattr(
                item,
                f"{prefix}_location_source",
                None,
            )
            location, location_source, place = self._resolve_known_location(
                latitude=latitude,
                longitude=longitude,
                existing_location=getattr(item, f"{prefix}_location", None),
                address=address,
                existing_source=existing_source,
            )
            result = {
                "location": location,
                "address": self._short_address(address),
                "latitude": latitude,
                "longitude": longitude,
                "location_source": location_source,
            }
            if place:
                result.update(
                    {
                        "user_place_id": place.get("place_id"),
                        "user_place_name": place.get("name"),
                        "user_place_distance_m": place.get("distance_m"),
                    }
                )
            return result

        latitude = getattr(item, "latitude", None)
        longitude = getattr(item, "longitude", None)
        address = getattr(item, "address", None)
        location, location_source, place = self._resolve_known_location(
            latitude=latitude,
            longitude=longitude,
            existing_location=getattr(item, "location", None),
            address=address,
            existing_source=getattr(item, "location_source", None),
        )
        result = {
            "location": location,
            "address": self._short_address(address),
            "latitude": latitude,
            "longitude": longitude,
            "location_source": location_source,
        }
        if place:
            result.update(
                {
                    "user_place_id": place.get("place_id"),
                    "user_place_name": place.get("name"),
                    "user_place_distance_m": place.get("distance_m"),
                }
            )
        return result

    def _build_timeline(self, journey) -> tuple[list[dict[str, Any]], int]:
        """Build start, trip, pause, charge and end timeline entries."""

        timeline: list[dict[str, Any]] = []
        total_pause_seconds = 0
        items = list(journey.items)

        charge_buffers: dict[int, dict[str, int]] = {}
        charging_buffer_limit_seconds = 180

        for gap_index in range(len(items) - 1):
            current_item = items[gap_index]
            following_item = items[gap_index + 1]
            gap_seconds = self._seconds_between(
                current_item.end_time,
                following_item.start_time,
            )

            if gap_seconds <= 0 or gap_seconds > charging_buffer_limit_seconds:
                continue

            if following_item.item_type == "charge":
                charge_buffers.setdefault(gap_index + 1, {})[
                    "arrival_buffer_seconds"
                ] = gap_seconds
            elif current_item.item_type == "charge":
                charge_buffers.setdefault(gap_index, {})[
                    "departure_buffer_seconds"
                ] = gap_seconds

        first_item = items[0] if items else None
        last_item = items[-1] if items else None

        if first_item is not None:
            start_location = self._item_start_location(first_item)
        else:
            start_location, _start_source, _start_place = (
                self._resolve_known_location(
                    latitude=journey.start_latitude,
                    longitude=journey.start_longitude,
                    address=journey.start_address,
                )
            )

        if last_item is not None:
            end_location = self._item_end_location(last_item)
        else:
            end_location, _end_source, _end_place = (
                self._resolve_known_location(
                    latitude=journey.end_latitude,
                    longitude=journey.end_longitude,
                    address=journey.end_address,
                )
            )

        timeline.append(
            {
                "type": "start",
                "time": journey.start_time,
                "time_formatted": self._format_clock(journey.start_time),
                "location": start_location,
                "display_location": start_location,
                "address": self._short_address(journey.start_address),
                "latitude": journey.start_latitude,
                "longitude": journey.start_longitude,
            }
        )

        for index, item in enumerate(items):
            duration_seconds = (
                getattr(item, "duration_seconds", None)
                or self._seconds_between(item.start_time, item.end_time)
            )

            if item.item_type == "trip":
                distance_km = self._optional_number(
                    getattr(item, "distance_km", None),
                    1,
                )
                energy_kwh = self._optional_number(
                    getattr(item, "energy_kwh", None),
                    2,
                )
                start_soc = self._optional_number(
                    getattr(item, "start_soc", None),
                    1,
                )
                end_soc = self._optional_number(
                    getattr(item, "end_soc", None),
                    1,
                )

                start_details = self._item_location_details(
                    item, endpoint="start"
                )
                end_details = self._item_location_details(
                    item, endpoint="end"
                )

                entry = {
                    "type": "trip",
                    "id": item.item_id,
                    "start_time": item.start_time,
                    "end_time": item.end_time,
                    "start_time_formatted": self._format_clock(item.start_time),
                    "end_time_formatted": self._format_clock(item.end_time),
                    "duration_seconds": duration_seconds,
                    "duration": format_duration(duration_seconds),
                    "start_location": start_details.get("location"),
                    "end_location": end_details.get("location"),
                    "display_start_location": start_details.get("location"),
                    "display_end_location": end_details.get("location"),
                    "start_address": self._short_address(
                        getattr(item, "start_address", None)
                    ),
                    "end_address": self._short_address(
                        getattr(item, "end_address", None)
                    ),
                    "start_latitude": getattr(
                        item,
                        "start_latitude",
                        None,
                    ),
                    "start_longitude": getattr(
                        item,
                        "start_longitude",
                        None,
                    ),
                    "end_latitude": getattr(item, "end_latitude", None),
                    "end_longitude": getattr(item, "end_longitude", None),
                    "start_location_source": start_details.get(
                        "location_source"
                    ),
                    "end_location_source": end_details.get(
                        "location_source"
                    ),
                    "start_user_place_id": start_details.get(
                        "user_place_id"
                    ),
                    "start_user_place_name": start_details.get(
                        "user_place_name"
                    ),
                    "start_user_place_distance_m": start_details.get(
                        "user_place_distance_m"
                    ),
                    "end_user_place_id": end_details.get("user_place_id"),
                    "end_user_place_name": end_details.get("user_place_name"),
                    "end_user_place_distance_m": end_details.get(
                        "user_place_distance_m"
                    ),
                    "distance_km": distance_km,
                    "energy_used_kwh": energy_kwh,
                    "start_soc": start_soc,
                    "end_soc": end_soc,
                    "soc_used": self._soc_used(start_soc, end_soc),
                    "consumption_kwh_100km": self._consumption(
                        distance_km,
                        energy_kwh,
                    ),
                }
            else:
                location_details = self._item_location_details(item)
                start_soc = self._optional_number(
                    getattr(item, "start_soc", None),
                    1,
                )
                end_soc = self._optional_number(
                    getattr(item, "end_soc", None),
                    1,
                )
                energy_kwh = self._optional_number(
                    getattr(item, "energy_kwh", None),
                    2,
                )

                buffers = charge_buffers.get(index, {})
                arrival_buffer_seconds = buffers.get(
                    "arrival_buffer_seconds", 0
                )
                departure_buffer_seconds = buffers.get(
                    "departure_buffer_seconds", 0
                )
                total_stop_duration_seconds = (
                    duration_seconds
                    + arrival_buffer_seconds
                    + departure_buffer_seconds
                )

                entry = {
                    "type": "charge",
                    "id": item.item_id,
                    "start_time": item.start_time,
                    "end_time": item.end_time,
                    "start_time_formatted": self._format_clock(item.start_time),
                    "end_time_formatted": self._format_clock(item.end_time),
                    "duration_seconds": duration_seconds,
                    "duration": format_duration(duration_seconds),
                    "arrival_buffer_seconds": arrival_buffer_seconds or None,
                    "arrival_buffer": (
                        format_duration(arrival_buffer_seconds)
                        if arrival_buffer_seconds
                        else None
                    ),
                    "departure_buffer_seconds": (
                        departure_buffer_seconds or None
                    ),
                    "departure_buffer": (
                        format_duration(departure_buffer_seconds)
                        if departure_buffer_seconds
                        else None
                    ),
                    "total_stop_duration_seconds": (
                        total_stop_duration_seconds
                    ),
                    "total_stop_duration": format_duration(
                        total_stop_duration_seconds
                    ),
                    **location_details,
                    "display_location": location_details.get("location"),
                    "start_soc": start_soc,
                    "end_soc": end_soc,
                    "soc_added": self._soc_added(start_soc, end_soc),
                    "energy_charged_kwh": energy_kwh,
                    "energy_billed_kwh": self._optional_number(
                        getattr(item, "energy_billed_kwh", None),
                        2,
                    ),
                    "cost_total": self._optional_number(
                        getattr(item, "cost_total", None),
                        2,
                    ),
                    "energy_cost": self._optional_number(
                        getattr(item, "energy_cost", None),
                        2,
                    ),
                    "energy_price_per_kwh": self._optional_number(
                        getattr(item, "energy_price_per_kwh", None),
                        4,
                    ),
                    "effective_price_per_kwh": self._optional_number(
                        getattr(item, "effective_price_per_kwh", None),
                        4,
                    ),
                    "currency": getattr(item, "currency", None),
                    "cost_source": getattr(item, "cost_source", None),
                }

            timeline.append(
                {
                    key: value
                    for key, value in entry.items()
                    if value is not None
                }
            )

            if index >= len(items) - 1:
                continue

            next_item = items[index + 1]
            pause_seconds = self._seconds_between(
                item.end_time,
                next_item.start_time,
            )

            if pause_seconds <= 0:
                continue

            if (
                pause_seconds <= charging_buffer_limit_seconds
                and (
                    item.item_type == "charge"
                    or next_item.item_type == "charge"
                )
            ):
                continue

            total_pause_seconds += pause_seconds
            pause_location = self._item_location_details(
                item,
                endpoint="end",
            )

            pause_id = build_pause_id(item.item_id, next_item.item_id)
            override = getattr(journey, "pause_overrides", {}).get(
                pause_id, {}
            )
            if not isinstance(override, dict):
                override = {}

            auto_place = None
            user_place_storage = getattr(
                self.coordinator, "user_place_storage", None
            )
            if user_place_storage is not None:
                auto_place = user_place_storage.resolve_cached(
                    pause_location.get("latitude"),
                    pause_location.get("longitude"),
                )

            pause_soc_start = self._optional_number(
                getattr(item, "end_soc", None),
                1,
            )
            pause_soc_end = self._optional_number(
                getattr(next_item, "start_soc", None),
                1,
            )
            pause_soc_delta = None
            battery_energy_change_kwh = None

            if pause_soc_start is not None and pause_soc_end is not None:
                pause_soc_delta = round(
                    pause_soc_end - pause_soc_start,
                    1,
                )

                battery_capacity_kwh = self._optional_number(
                    getattr(journey, "battery_capacity_kwh", None),
                    2,
                )
                if battery_capacity_kwh is not None:
                    battery_energy_change_kwh = round(
                        pause_soc_delta
                        / 100.0
                        * battery_capacity_kwh,
                        2,
                    )

            pause_entry = {
                "type": "pause",
                "id": pause_id,
                "start_time": item.end_time,
                "end_time": next_item.start_time,
                "start_time_formatted": self._format_clock(item.end_time),
                "end_time_formatted": self._format_clock(
                    next_item.start_time
                ),
                "duration_seconds": pause_seconds,
                "duration": format_duration(pause_seconds),
                "after": item.item_type,
                "before": next_item.item_type,
                **pause_location,
                "soc_start": pause_soc_start,
                "soc_end": pause_soc_end,
                "soc_delta": pause_soc_delta,
                "battery_energy_change_kwh": (
                    battery_energy_change_kwh
                ),
                "category": (
                    override.get("category")
                    or (auto_place or {}).get("category")
                ),
                "title": override.get("title"),
                "note": (
                    override.get("note")
                    or (auto_place or {}).get("description")
                ),
                "user_place_id": (auto_place or {}).get("place_id"),
                "user_place_name": (auto_place or {}).get("name"),
                "user_place_distance_m": (auto_place or {}).get("distance_m"),
                "cost_total": override.get("cost_total"),
                "currency": override.get("currency"),
                "edited": bool(override),
                "updated_at": override.get("updated_at"),
            }

            manual_location = override.get("location")
            if manual_location:
                pause_entry["location"] = manual_location
                pause_entry["display_location"] = manual_location
                pause_entry["location_source"] = "manual"
            elif (
                pause_location.get("location_source") != "ha_zone"
                and auto_place
                and auto_place.get("name")
            ):
                pause_entry["location"] = auto_place["name"]
                pause_entry["display_location"] = auto_place["name"]
                pause_entry["location_source"] = "user_place"

            timeline.append(
                {
                    key: value
                    for key, value in pause_entry.items()
                    if value is not None
                }
            )

        timeline.append(
            {
                "type": "end",
                "time": journey.end_time,
                "time_formatted": self._format_clock(journey.end_time),
                "location": end_location,
                "display_location": end_location,
                "address": self._short_address(journey.end_address),
                "latitude": journey.end_latitude,
                "longitude": journey.end_longitude,
            }
        )

        allowed_fields = {
            "start": {
                "type",
                "time_formatted",
                "location",
            },
            "trip": {
                "type",
                "start_time_formatted",
                "end_time_formatted",
                "duration",
                "distance_km",
                "start_soc",
                "end_soc",
                "soc_used",
                "energy_used_kwh",
                "consumption_kwh_100km",
                "start_location",
                "end_location",
            },
            "pause": {
                "type",
                "id",
                "start_time",
                "end_time",
                "start_time_formatted",
                "duration_seconds",
                "duration",
                "title",
                "category",
                "location",
                "note",
                "soc_start",
                "soc_end",
                "soc_delta",
                "battery_energy_change_kwh",
                "cost_total",
                "currency",
                "edited",
            },
            "charge": {
                "type",
                "start_time_formatted",
                "end_time_formatted",
                "arrival_buffer_seconds",
                "arrival_buffer",
                "duration",
                "departure_buffer_seconds",
                "departure_buffer",
                "total_stop_duration_seconds",
                "total_stop_duration",
                "start_soc",
                "end_soc",
                "soc_added",
                "energy_charged_kwh",
                "energy_billed_kwh",
                "cost_total",
                "currency",
                "energy_price_per_kwh",
                "effective_price_per_kwh",
                "cost_source",
                "location",
            },
            "end": {
                "type",
                "time_formatted",
                "location",
            },
        }

        compact_timeline = [
            {
                key: value
                for key, value in entry.items()
                if key in allowed_fields.get(
                    str(entry.get("type") or ""),
                    {"type"},
                )
                and value is not None
            }
            for entry in timeline
        ]

        return compact_timeline, total_pause_seconds

    async def _async_refresh(self) -> None:
        """Load and prepare the last completed Journey."""

        if self.storage is None:
            self._journey = None
            self._attr_native_value = None
            self._attributes = {}
            return

        self._journey = await self.storage.load_last_journey()

        if self._journey is None:
            self._attr_native_value = None
            self._attributes = {}
            return

        journey = self._journey
        timeline, pause_seconds = self._build_timeline(journey)

        distance = round(float(journey.distance_km or 0), 1)
        total_duration = int(journey.total_duration_seconds or 0)

        items = list(journey.items)
        first_item = items[0] if items else None
        last_item = items[-1] if items else None

        self._attr_native_value = (
            f"{distance:g} km · "
            f"{self._format_duration_compact(total_duration)}"
        )

        self._attributes = {
            "date": journey.date,
            "distance_km": distance,
            "total_duration": format_duration(total_duration),
            "driving_duration": format_duration(
                journey.driving_duration_seconds
            ),
            "pause_duration": format_duration(pause_seconds),
            "charging_duration": format_duration(
                journey.charging_duration_seconds
            ),
            "energy_used_kwh": journey.energy_used_kwh,
            "energy_charged_kwh": journey.energy_charged_kwh,
            "battery_energy_balance_kwh": (
                journey.battery_energy_balance_kwh
            ),
            "total_energy_flow_kwh": journey.total_energy_flow_kwh,
            "currency": journey.currency,
            "charging_cost_total": journey.charging_cost_total,
            "charging_energy_cost": journey.charging_energy_cost,
            "charging_additional_cost": (
                journey.charging_additional_cost
            ),
            "average_charging_price_per_kwh": (
                journey.average_charging_price_per_kwh
            ),
            "battery_capacity_kwh": journey.battery_capacity_kwh,
            "start_soc": journey.start_soc,
            "end_soc": journey.end_soc,
            "soc_delta": journey.soc_delta,
            "battery_energy_delta_kwh": (
                journey.battery_energy_delta_kwh
            ),
            "soc_used": journey.soc_used,
            "soc_charged": journey.soc_charged,
            "soc_adjustment": journey.soc_adjustment,
            "soc_adjustment_kwh": journey.soc_adjustment_kwh,
            "average_consumption_kwh_100km": (
                journey.average_consumption_kwh_100km
            ),
            "timeline": timeline,
        }

    @property
    def available(self) -> bool:
        """Return whether Journey data is available."""

        return self._journey is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return dashboard-ready Journey attributes."""

        return self._attributes

    @property
    def device_info(self):
        """Return device information."""

        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogJourneyHistorySensor(FordTriplogLastJourneyOverviewSensor):
    """Expose the archived Journey for the selected History date."""

    _attr_has_entity_name = True
    _attr_translation_key = "journey_history"
    _attr_unique_id = "ford_triplog_journey_history"
    _attr_icon = "mdi:map-clock-outline"

    def __init__(
        self,
        coordinator,
        storage,
        translations,
        entry_id: str,
        receipt_storage=None,
    ) -> None:
        super().__init__(coordinator, storage, translations)
        self.entry_id = entry_id
        self.receipt_storage = receipt_storage
        self._selected_date = None
        self._journeys = []

    @property
    def _selection_key(self) -> str:
        return f"route_history_selected_date_{self.entry_id}"

    async def async_added_to_hass(self) -> None:
        """Load state and subscribe to Journey rebuild/update notifications."""

        data = self.hass.data[DOMAIN][self.entry_id]
        data["journey_history_sensor"] = self
        self._selected_date = data.get(self._selection_key)

        # This subclass overrides the parent lifecycle hook, so it must
        # explicitly retain the parent Journey update subscription. Without
        # this, a rebuilt Journey is written to SQLite but the selected-date
        # History sensor keeps its stale attributes until the date is changed
        # or the integration is reloaded.
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LAST_JOURNEY_UPDATED,
                self._handle_journey_update,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_VEHICLE_CONTEXT_UPDATED,
                self._handle_journey_update,
            )
        )

        await self._async_refresh()

    async def async_will_remove_from_hass(self) -> None:
        data = self.hass.data.get(DOMAIN, {}).get(self.entry_id, {})
        if data.get("journey_history_sensor") is self:
            data.pop("journey_history_sensor", None)

    async def async_set_selected_date(self, selected_date: str | None) -> None:
        self._selected_date = selected_date
        await self._async_refresh()
        self.async_write_ha_state()

    async def _async_pause_receipts_by_id(
        self,
    ) -> dict[str, list[dict[str, Any]]]:
        """Return stored pause receipts grouped by pause ID."""

        grouped: dict[str, list[dict[str, Any]]] = {}

        if self.receipt_storage is None:
            return grouped

        try:
            receipts = await self.receipt_storage.async_list()
        except (OSError, RuntimeError, ValueError):
            _LOGGER.exception("Unable to load pause receipts for Journey History")
            return grouped

        for receipt in receipts:
            if str(receipt.get("target_type") or "") != "pause":
                continue

            target_id = str(receipt.get("target_id") or "").strip()
            receipt_id = str(receipt.get("receipt_id") or "").strip()
            if not target_id or not receipt_id:
                continue

            signed_path = async_sign_path(
                self.hass,
                f"/api/ford_triplog/receipts/{receipt_id}",
                timedelta(hours=24),
                use_content_user=True,
            )

            item = {
                "receipt_id": receipt_id,
                "filename": (
                    receipt.get("original_filename")
                    or receipt.get("filename")
                    or receipt_id
                ),
                "stored_filename": receipt.get("filename"),
                "media_type": receipt.get("media_type"),
                "size_bytes": receipt.get("size_bytes"),
                "created_at": receipt.get("created_at"),
                "note": receipt.get("note"),
                "receipt_url": signed_path,
            }

            grouped.setdefault(target_id, []).append(
                {
                    key: value
                    for key, value in item.items()
                    if value is not None
                }
            )

        return grouped

    @staticmethod
    def _build_pause_receipt_entries(
        timeline: list[dict[str, Any]],
        receipts_by_pause: dict[str, list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        """Build compact pause entries that actually have receipts."""

        pause_entries: list[dict[str, Any]] = []

        for entry in timeline:
            if str(entry.get("type") or "") != "pause":
                continue

            pause_id = str(entry.get("id") or "").strip()
            if not pause_id:
                continue

            receipts = receipts_by_pause.get(pause_id, [])
            if not receipts:
                continue

            pause_entry = {
                "pause_id": pause_id,
                "start_time": entry.get("start_time"),
                "end_time": entry.get("end_time"),
                "start_time_formatted": entry.get("start_time_formatted"),
                "duration_seconds": entry.get("duration_seconds"),
                "duration": entry.get("duration"),
                "title": entry.get("title"),
                "category": entry.get("category"),
                "location": entry.get("location"),
                "note": entry.get("note"),
                "cost_total": entry.get("cost_total"),
                "currency": entry.get("currency"),
                "receipts": receipts,
            }

            pause_entries.append(
                {
                    key: value
                    for key, value in pause_entry.items()
                    if value is not None
                }
            )

        return pause_entries

    @staticmethod
    def _items_for_date(journey: Any, selected_date: str) -> list[Any]:
        """Return Journey items that started on the selected local date."""

        return [
            item
            for item in list(getattr(journey, "items", []) or [])
            if _local_calendar_date(getattr(item, "start_time", None))
            == selected_date
        ]

    @staticmethod
    def _daily_journey_view(journey: Any, items: list[Any], date_value: str):
        """Return a shallow Journey view containing only one calendar day."""

        daily = copy.copy(journey)
        daily.items = list(items)
        daily.date = date_value

        if not items:
            return daily

        first_item = items[0]
        last_item = items[-1]
        daily.start_time = getattr(first_item, "start_time", None)
        daily.end_time = getattr(last_item, "end_time", None)

        if getattr(first_item, "item_type", None) == "trip":
            daily.start_address = getattr(first_item, "start_address", None)
            daily.start_latitude = getattr(first_item, "start_latitude", None)
            daily.start_longitude = getattr(first_item, "start_longitude", None)
        else:
            daily.start_address = getattr(first_item, "address", None)
            daily.start_latitude = getattr(first_item, "latitude", None)
            daily.start_longitude = getattr(first_item, "longitude", None)

        if getattr(last_item, "item_type", None) == "trip":
            daily.end_address = getattr(last_item, "end_address", None)
            daily.end_latitude = getattr(last_item, "end_latitude", None)
            daily.end_longitude = getattr(last_item, "end_longitude", None)
        else:
            daily.end_address = getattr(last_item, "address", None)
            daily.end_latitude = getattr(last_item, "latitude", None)
            daily.end_longitude = getattr(last_item, "longitude", None)

        return daily

    async def _async_refresh(self) -> None:
        """Load and aggregate Journey content for the selected calendar date."""

        if self.storage is None or not self._selected_date:
            self._journey = None
            self._journeys = []
            self._attr_native_value = None
            self._attributes = {}
            return

        all_journeys = await self.storage.get_all_journeys()
        daily_matches: list[tuple[Any, list[Any]]] = []

        for journey in all_journeys:
            day_items = self._items_for_date(journey, self._selected_date)
            if day_items:
                daily_matches.append((journey, day_items))
                continue

            # Backward compatibility for old/empty Journeys that do not have
            # usable item timestamps.
            if (
                not list(getattr(journey, "items", []) or [])
                and str(journey.date or "") == self._selected_date
            ):
                daily_matches.append((journey, []))

        daily_matches.sort(
            key=lambda pair: (
                str(
                    getattr(pair[1][0], "start_time", None)
                    if pair[1]
                    else getattr(pair[0], "start_time", "")
                    or ""
                ),
                str(getattr(pair[0], "journey_id", "") or ""),
            )
        )

        matches = [pair[0] for pair in daily_matches]
        self._journeys = matches
        self._attr_native_value = self._selected_date

        if not daily_matches:
            self._journey = None
            self._attributes = {
                "date": self._selected_date,
                "journey_count": 0,
                "journeys": [],
            }
            return

        self._journey = matches[-1]

        def _number(value: Any) -> float:
            try:
                return float(value or 0)
            except (TypeError, ValueError):
                return 0.0

        timeline: list[dict[str, Any]] = []
        pause_seconds = 0
        receipts_by_pause = await self._async_pause_receipts_by_id()
        slices: list[tuple[Any, list[Any], Any]] = []

        for journey, day_items in daily_matches:
            daily_journey = (
                self._daily_journey_view(
                    journey, day_items, self._selected_date
                )
                if day_items
                else journey
            )
            journey_timeline, journey_pause_seconds = self._build_timeline(
                daily_journey
            )
            timeline.extend(journey_timeline)
            pause_seconds += int(journey_pause_seconds or 0)
            slices.append((journey, day_items, daily_journey))

        selected_items = [
            item
            for _journey, day_items, _daily in slices
            for item in day_items
        ]
        fallback_journeys = [
            journey
            for journey, day_items, _daily in slices
            if not day_items
        ]
        trip_items = [
            item
            for item in selected_items
            if getattr(item, "item_type", None) == "trip"
        ]
        charge_items = [
            item
            for item in selected_items
            if getattr(item, "item_type", None) == "charge"
        ]

        distance_km = sum(
            _number(getattr(item, "distance_km", None))
            for item in trip_items
        ) + sum(_number(j.distance_km) for j in fallback_journeys)
        driving_duration_seconds = sum(
            int(
                getattr(item, "duration_seconds", None)
                or _interval_seconds(item.start_time, item.end_time)
            )
            for item in trip_items
        ) + sum(
            int(j.driving_duration_seconds or 0)
            for j in fallback_journeys
        )
        charging_duration_seconds = sum(
            int(
                getattr(item, "duration_seconds", None)
                or _interval_seconds(item.start_time, item.end_time)
            )
            for item in charge_items
        ) + sum(
            int(j.charging_duration_seconds or 0)
            for j in fallback_journeys
        )
        total_duration_seconds = sum(
            _interval_seconds(daily.start_time, daily.end_time)
            for _journey, day_items, daily in slices
            if day_items
        ) + sum(
            int(j.total_duration_seconds or 0)
            for j in fallback_journeys
        )

        energy_used_kwh = sum(
            _number(getattr(item, "energy_kwh", None))
            for item in trip_items
        ) + sum(_number(j.energy_used_kwh) for j in fallback_journeys)
        energy_charged_kwh = sum(
            _number(getattr(item, "energy_kwh", None))
            for item in charge_items
        ) + sum(_number(j.energy_charged_kwh) for j in fallback_journeys)
        charging_cost_total = sum(
            _number(getattr(item, "cost_total", None))
            for item in charge_items
        ) + sum(_number(j.charging_cost_total) for j in fallback_journeys)
        charging_energy_cost = sum(
            _number(getattr(item, "energy_cost", None))
            for item in charge_items
        ) + sum(_number(j.charging_energy_cost) for j in fallback_journeys)
        charging_additional_cost = max(
            0.0, charging_cost_total - charging_energy_cost
        )

        ordered_items = sorted(
            selected_items,
            key=lambda item: str(getattr(item, "start_time", "") or ""),
        )
        start_soc = None
        end_soc = None
        for item in ordered_items:
            start_soc = getattr(item, "start_soc", None)
            if start_soc is None:
                start_soc = getattr(item, "end_soc", None)
            if start_soc is not None:
                break
        for item in reversed(ordered_items):
            end_soc = getattr(item, "end_soc", None)
            if end_soc is None:
                end_soc = getattr(item, "start_soc", None)
            if end_soc is not None:
                break

        if not ordered_items and fallback_journeys:
            start_soc = next(
                (j.start_soc for j in fallback_journeys if j.start_soc is not None),
                None,
            )
            end_soc = next(
                (j.end_soc for j in reversed(fallback_journeys) if j.end_soc is not None),
                None,
            )

        soc_used = sum(
            max(
                0.0,
                float(getattr(item, "start_soc"))
                - float(getattr(item, "end_soc")),
            )
            for item in trip_items
            if getattr(item, "start_soc", None) is not None
            and getattr(item, "end_soc", None) is not None
        ) + sum(_number(j.soc_used) for j in fallback_journeys)
        soc_charged = sum(
            max(
                0.0,
                float(getattr(item, "end_soc"))
                - float(getattr(item, "start_soc")),
            )
            for item in charge_items
            if getattr(item, "start_soc", None) is not None
            and getattr(item, "end_soc", None) is not None
        ) + sum(_number(j.soc_charged) for j in fallback_journeys)

        soc_adjustment = 0.0
        previous_end_soc = None
        for item in ordered_items:
            item_start_soc = getattr(item, "start_soc", None)
            item_end_soc = getattr(item, "end_soc", None)
            if previous_end_soc is not None and item_start_soc is not None:
                soc_adjustment += float(item_start_soc) - float(previous_end_soc)
            if item_end_soc is not None:
                previous_end_soc = float(item_end_soc)
            elif item_start_soc is not None:
                previous_end_soc = float(item_start_soc)
        soc_adjustment += sum(
            _number(j.soc_adjustment) for j in fallback_journeys
        )

        soc_delta = (
            round(float(end_soc) - float(start_soc), 1)
            if start_soc is not None and end_soc is not None
            else round(
                sum(_number(j.soc_delta) for j in fallback_journeys), 1
            )
        )

        battery_capacity_kwh = next(
            (
                getattr(journey, "battery_capacity_kwh", None)
                for journey in matches
                if getattr(journey, "battery_capacity_kwh", None) is not None
            ),
            None,
        )
        battery_energy_delta_kwh = (
            soc_delta * float(battery_capacity_kwh) / 100.0
            if battery_capacity_kwh is not None
            else 0.0
        )
        soc_adjustment_kwh = (
            soc_adjustment * float(battery_capacity_kwh) / 100.0
            if battery_capacity_kwh is not None
            else 0.0
        )
        battery_energy_balance_kwh = energy_charged_kwh - energy_used_kwh
        total_energy_flow_kwh = energy_charged_kwh + abs(energy_used_kwh)

        average_consumption = (
            round((energy_used_kwh / distance_km) * 100, 1)
            if distance_km > 0
            else None
        )
        average_charging_price = (
            round(charging_cost_total / energy_charged_kwh, 4)
            if energy_charged_kwh > 0
            else None
        )

        currencies = {
            str(getattr(item, "currency", "")).strip().upper()
            for item in charge_items
            if getattr(item, "currency", None)
        }
        currencies.update(
            str(j.currency).strip().upper()
            for j in fallback_journeys
            if getattr(j, "currency", None)
        )
        currency = next(iter(currencies)) if len(currencies) == 1 else None

        pause_receipt_entries = self._build_pause_receipt_entries(
            timeline, receipts_by_pause
        )

        daily_summaries = []
        for journey, day_items, daily in slices:
            if day_items:
                daily_summaries.append(
                    {
                        "journey_id": journey.journey_id,
                        "date": self._selected_date,
                        "start_time": daily.start_time,
                        "end_time": daily.end_time,
                        "distance_km": round(
                            sum(
                                _number(getattr(item, "distance_km", None))
                                for item in day_items
                                if getattr(item, "item_type", None) == "trip"
                            ),
                            1,
                        ),
                        "trip_count": sum(
                            1
                            for item in day_items
                            if getattr(item, "item_type", None) == "trip"
                        ),
                        "charge_count": sum(
                            1
                            for item in day_items
                            if getattr(item, "item_type", None) == "charge"
                        ),
                    }
                )
            else:
                daily_summaries.append(
                    {
                        "journey_id": journey.journey_id,
                        "date": journey.date,
                        "start_time": journey.start_time,
                        "end_time": journey.end_time,
                        "distance_km": journey.distance_km,
                        "trip_count": journey.trip_count,
                        "charge_count": journey.charge_count,
                    }
                )

        self._attributes = {
            "date": self._selected_date,
            "journey_count": len(daily_matches),
            "journey_id": matches[-1].journey_id,
            "distance_km": round(distance_km, 1),
            "total_duration": format_duration(total_duration_seconds),
            "driving_duration": format_duration(driving_duration_seconds),
            "pause_duration": format_duration(pause_seconds),
            "charging_duration": format_duration(charging_duration_seconds),
            "energy_used_kwh": round(energy_used_kwh, 2),
            "energy_charged_kwh": round(energy_charged_kwh, 2),
            "battery_energy_balance_kwh": round(
                battery_energy_balance_kwh, 2
            ),
            "total_energy_flow_kwh": round(total_energy_flow_kwh, 2),
            "currency": currency,
            "charging_cost_total": round(charging_cost_total, 2),
            "charging_energy_cost": round(charging_energy_cost, 2),
            "charging_additional_cost": round(
                charging_additional_cost, 2
            ),
            "average_charging_price_per_kwh": average_charging_price,
            "battery_capacity_kwh": battery_capacity_kwh,
            "start_soc": start_soc,
            "end_soc": end_soc,
            "soc_delta": soc_delta,
            "battery_energy_delta_kwh": round(
                battery_energy_delta_kwh, 2
            ),
            "soc_used": round(soc_used, 1),
            "soc_charged": round(soc_charged, 1),
            "soc_adjustment": round(soc_adjustment, 1),
            "soc_adjustment_kwh": round(soc_adjustment_kwh, 2),
            "average_consumption_kwh_100km": average_consumption,
            "timeline": timeline,
            "pause_receipts": pause_receipt_entries,
            "pause_receipt_count": sum(
                len(entry.get("receipts", []))
                for entry in pause_receipt_entries
            ),
            "journeys": daily_summaries,
        }

    @property
    def available(self) -> bool:
        return bool(self._selected_date)


class FordTriplogChargingHistorySensor(SensorEntity):
    """Expose archived charging sessions for the selected History date."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "charging_history"
    _attr_unique_id = "ford_triplog_charging_history"
    _attr_icon = "mdi:ev-station"

    def __init__(
        self,
        charge_manager,
        receipt_storage,
        entry_id: str,
    ) -> None:
        self.charge_manager = charge_manager
        self.receipt_storage = receipt_storage
        self.entry_id = entry_id
        self._selected_date: str | None = None
        self._attr_native_value = None
        self._attributes: dict[str, Any] = {}

    @property
    def _selection_key(self) -> str:
        return f"route_history_selected_date_{self.entry_id}"

    async def async_added_to_hass(self) -> None:
        """Register for History date selection and charge archive updates."""
        data = self.hass.data[DOMAIN][self.entry_id]
        data["charging_history_sensor"] = self
        self._selected_date = data.get(self._selection_key)

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CHARGE_DATA_UPDATED,
                self._handle_charge_data_updated,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_VEHICLE_CONTEXT_UPDATED,
                self._handle_charge_data_updated,
            )
        )

        await self._async_refresh()

    @callback
    def _handle_charge_data_updated(self, *_args: Any) -> None:
        """Refresh the selected charging History date."""

        self.hass.async_create_task(self._async_refresh_and_write())

    async def _async_refresh_and_write(self) -> None:
        """Reload charging History and publish the new sensor state."""

        await self._async_refresh()
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        data = self.hass.data.get(DOMAIN, {}).get(self.entry_id, {})
        if data.get("charging_history_sensor") is self:
            data.pop("charging_history_sensor", None)

    async def async_set_selected_date(self, selected_date: str | None) -> None:
        self._selected_date = selected_date
        await self._async_refresh()
        self.async_write_ha_state()

    @staticmethod
    def _parse_datetime(value: Any) -> datetime | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
        return parsed

    @classmethod
    def _local_date(cls, value: Any) -> str | None:
        parsed = cls._parse_datetime(value)
        if parsed is None:
            return None
        return dt_util.as_local(parsed).date().isoformat()

    @classmethod
    def _duration_seconds(cls, start: Any, end: Any) -> int | None:
        start_dt = cls._parse_datetime(start)
        end_dt = cls._parse_datetime(end)
        if start_dt is None or end_dt is None:
            return None
        return max(0, int((end_dt - start_dt).total_seconds()))

    @staticmethod
    def _optional_float(value: Any, digits: int = 2) -> float | None:
        if value is None:
            return None
        try:
            return round(float(value), digits)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _display_location(data: dict[str, Any]) -> str | None:
        for key in (
            "manual_location",
            "charging_site_name",
            "charging_site_brand",
            "charging_site_operator",
            "charging_site_network",
        ):
            value = data.get(key)
            if value and str(value).strip().upper() != "UNKNOWN":
                return str(value).strip()

        address = data.get("start_address")
        if isinstance(address, dict):
            return format_address_short(address) or None
        if address:
            return str(address).strip() or None
        return None

    async def _async_refresh(self) -> None:
        if self.charge_manager is None or not self._selected_date:
            self._attr_native_value = None
            self._attributes = {}
            return

        charges = await self.charge_manager.async_get_charges(
            newest_first=False
        )

        receipts_by_charge: dict[str, list[dict[str, Any]]] = {}
        if self.receipt_storage is not None:
            all_receipts = await self.receipt_storage.async_list()
            for receipt in all_receipts:
                if str(receipt.get("target_type") or "") != "charge":
                    continue
                target_id = str(receipt.get("target_id") or "").strip()
                receipt_id = str(receipt.get("receipt_id") or "").strip()
                if not target_id or not receipt_id:
                    continue

                receipt_path = (
                    f"/api/ford_triplog/receipts/{receipt_id}"
                )
                signed_path = async_sign_path(
                    self.hass,
                    receipt_path,
                    timedelta(hours=24),
                    use_content_user=True,
                )
                receipt_url = signed_path

                receipt_entry = {
                    "receipt_id": receipt_id,
                    "filename": (
                        receipt.get("original_filename")
                        or receipt.get("filename")
                        or receipt_id
                    ),
                    "stored_filename": receipt.get("filename"),
                    "media_type": receipt.get("media_type"),
                    "size_bytes": receipt.get("size_bytes"),
                    "created_at": receipt.get("created_at"),
                    "note": receipt.get("note"),
                    "ocr_status": receipt.get("ocr_status"),
                    "receipt_url": receipt_url,
                }
                receipts_by_charge.setdefault(target_id, []).append(
                    {
                        key: value
                        for key, value in receipt_entry.items()
                        if value is not None
                    }
                )

        selected = []
        for charge in charges:
            data = charge.to_dict()
            charge_date = self._local_date(
                data.get("start_time") or data.get("created")
            )
            if charge_date == self._selected_date:
                selected.append(data)

        selected.sort(
            key=lambda item: (
                str(item.get("start_time") or ""),
                str(item.get("charge_id") or ""),
            )
        )

        charge_entries: list[dict[str, Any]] = []
        total_vehicle_energy = 0.0
        total_billed_energy = 0.0
        total_cost = 0.0
        total_duration_seconds = 0
        currencies: set[str] = set()

        for data in selected:
            duration_seconds = charging_duration_seconds(data)
            vehicle_energy = self._optional_float(data.get("energy_added_kwh"))
            billed_energy = self._optional_float(data.get("energy_billed_kwh"))
            cost_total = self._optional_float(data.get("cost_total"))
            currency = str(data.get("currency") or "").strip().upper()

            if vehicle_energy is not None:
                total_vehicle_energy += vehicle_energy
            if billed_energy is not None:
                total_billed_energy += billed_energy
            if cost_total is not None:
                total_cost += cost_total
            if duration_seconds is not None:
                total_duration_seconds += duration_seconds
            if currency:
                currencies.add(currency)

            price_diagnostics = dynamic_price_diagnostics(data)
            entry = {
                "charge_id": data.get("charge_id"),
                "start_time": data.get("start_time"),
                "end_time": charging_end_time(data),
                "plug_out_time": data.get("end_time"),
                "plug_duration_seconds": plug_duration_seconds(data),
                "duration_seconds": duration_seconds,
                "duration": (
                    format_duration(duration_seconds)
                    if duration_seconds is not None
                    else None
                ),
                "location": self._display_location(data),
                "start_latitude": data.get("start_latitude"),
                "start_longitude": data.get("start_longitude"),
                "start_soc": data.get("start_soc"),
                "end_soc": data.get("end_soc"),
                "initial_start_soc": data.get("initial_start_soc"),
                "stabilized_start_soc": data.get("stabilized_start_soc"),
                "start_soc_source": data.get("start_soc_source"),
                "completion_soc": data.get("completion_soc"),
                "end_soc_source": data.get("end_soc_source"),
                "fordpass_start_soc": data.get("fordpass_start_soc"),
                "fordpass_end_soc": data.get("fordpass_end_soc"),
                "charging_type": data.get("charging_type"),
                "energy_added_kwh": data.get("energy_added_kwh"),
                "energy_added_kwh_fordpass": data.get(
                    "energy_added_kwh_fordpass"
                ),
                "energy_added_kwh_charging_status": data.get(
                    "energy_added_kwh_charging_status"
                ),
                "energy_added_kwh_calculated": data.get(
                    "energy_added_kwh_calculated"
                ),
                "charger_energy_output_kwh": data.get(
                    "charger_energy_output_kwh"
                ),
                "last_live_charging_soc": data.get(
                    "last_live_charging_soc"
                ),
                "last_live_charging_status": data.get(
                    "last_live_charging_status"
                ),
                "last_live_charging_updated_at": data.get(
                    "last_live_charging_updated_at"
                ),
                "energy_billed_kwh": data.get("energy_billed_kwh"),
                "energy_source": data.get("energy_source"),
                "energy_billed_source": data.get("energy_billed_source"),
                "charging_loss_kwh": data.get("charging_loss_kwh"),
                "charging_loss_percent": data.get("charging_loss_percent"),
                "energy_cost": data.get("energy_cost"),
                "session_fee": data.get("session_fee"),
                "time_fee": data.get("time_fee"),
                "blocking_fee": data.get("blocking_fee"),
                "parking_fee": data.get("parking_fee"),
                "other_cost": data.get("other_cost"),
                "cost_total": data.get("cost_total"),
                "currency": data.get("currency"),
                "energy_price_per_kwh": data.get("energy_price_per_kwh"),
                "effective_price_per_kwh": data.get("effective_price_per_kwh"),
                "cost_source": data.get("cost_source"),
                "cost_verified": data.get("cost_verified"),
                "dynamic_price_status": price_diagnostics["dynamic_price_status"],
                "dynamic_price_interval_count": price_diagnostics["dynamic_price_interval_count"],
                "receipt_filename": data.get("receipt_filename"),
                "auto_memo": data.get("auto_memo"),
                "receipts": receipts_by_charge.get(
                    str(data.get("charge_id") or ""),
                    [],
                ),
                "charging_site_id": data.get("charging_site_id"),
                "charging_site_name": data.get("charging_site_name"),
                "charging_site_brand": data.get("charging_site_brand"),
                "charging_site_operator": data.get("charging_site_operator"),
                "charging_site_network": data.get("charging_site_network"),
                "trip_id": data.get("trip_id"),
                "previous_trip_id": data.get("previous_trip_id"),
                "notes": data.get("notes"),
                "tags": data.get("tags"),
            }
            charge_entries.append(
                {key: value for key, value in entry.items() if value is not None}
            )

        currency = next(iter(currencies)) if len(currencies) == 1 else None

        receipt_count = sum(
            len(entry.get("receipts", []))
            for entry in charge_entries
        )

        self._attr_native_value = self._selected_date
        self._attributes = {
            "date": self._selected_date,
            "charge_count": len(charge_entries),
            "receipt_count": receipt_count,
            "charging_duration_seconds": total_duration_seconds,
            "charging_duration": format_duration(total_duration_seconds),
            "energy_added_kwh": round(total_vehicle_energy, 2),
            "energy_billed_kwh": round(total_billed_energy, 2),
            "cost_total": round(total_cost, 2),
            "currency": currency,
            "charges": charge_entries,
        }

    @property
    def available(self) -> bool:
        return bool(self._selected_date)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._attributes

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogLastRouteSensor(SensorEntity):
    """Expose the last stored Route Tracker track as GeoJSON."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _unrecorded_attributes = frozenset({"geojson"})
    _attr_translation_key = "last_route"
    _attr_unique_id = "ford_triplog_last_route"
    _attr_icon = "mdi:map-marker-path"

    def __init__(
        self,
        coordinator,
        storage: FordTriplogRouteStorage | None,
    ) -> None:
        self.coordinator = coordinator
        self.storage = storage
        self._route: dict[str, Any] | None = None
        self._attr_native_value = None
        self._attributes: dict[str, Any] = {}

    async def async_added_to_hass(self) -> None:
        """Load the latest route and subscribe to completed-route updates."""

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LAST_ROUTE_UPDATED,
                self._handle_update,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_VEHICLE_CONTEXT_UPDATED,
                self._handle_update,
            )
        )
        await self._async_refresh()

    @callback
    def _handle_update(self, *_args: Any) -> None:
        """Refresh immediately after a completed route was stored."""

        self.hass.async_create_task(self._async_refresh_and_write())

    async def _async_refresh_and_write(self) -> None:
        """Refresh and write the current route state."""

        await self._async_refresh()
        self.async_write_ha_state()

    async def _async_refresh(self) -> None:
        """Load the most recently stored route and build GeoJSON."""

        if self.storage is None:
            self._route = None
            self._attr_native_value = None
            self._attributes = {}
            return

        route = await self.storage.async_load_latest_route()
        if not route:
            self._route = None
            self._attr_native_value = None
            self._attributes = {}
            return

        valid_points: list[dict[str, Any]] = []
        coordinates: list[list[float]] = []

        for point in route.get("points", []):
            if not isinstance(point, dict):
                continue
            try:
                latitude = float(point.get("latitude"))
                longitude = float(point.get("longitude"))
            except (TypeError, ValueError):
                continue

            coordinates.append([longitude, latitude])
            valid_points.append(point)

        if not coordinates:
            self._route = route
            self._attr_native_value = None
            self._attributes = {}
            return

        trip_id = str(route.get("trip_id") or "")
        source_type = route.get("source_type")
        start_time = valid_points[0].get("timestamp")
        end_time = valid_points[-1].get("timestamp")

        selected_geometry, geometry_source, match_status, match_reason = (
            choose_display_geometry(route)
        )
        selected_geometry = selected_geometry or {"type": "LineString", "coordinates": []}
        display_coordinates = geometry_coordinates(selected_geometry)
        osrm_distance_km = None
        osrm_confidence = None
        osrm_matched_tracepoints = None
        osrm_unmatched_tracepoints = None

        if geometry_source == "osrm":
            matched_route = route.get("matched_route") or {}
            if match_status == "complete":
                try:
                    osrm_distance_km = round(float(matched_route.get("distance_m")) / 1000, 3)
                except (TypeError, ValueError):
                    osrm_distance_km = None
            osrm_confidence = matched_route.get("confidence")
            osrm_matched_tracepoints = matched_route.get("matched_tracepoints")
            osrm_unmatched_tracepoints = matched_route.get("unmatched_tracepoints")

        # Missing GPS sections remain disconnected; never draw artificial
        # direct endpoint lines. The original GPS points remain stored.
        geojson = {
            "type": "Feature",
            "properties": {
                "trip_id": trip_id,
                "source_type": source_type,
                "geometry_source": geometry_source,
                "gps_quality_filtered": has_quality(valid_points) and geometry_source == "raw",
                "direct_line": geometry_source == "direct",
                "osrm_match_status": match_status,
                "osrm_match_reason": match_reason,
                "route_incomplete": match_status in ("incomplete", "partial"),
            },
            "geometry": selected_geometry,
        }

        self._route = route
        self._attr_native_value = trip_id or len(display_coordinates)

        position_coordinates = display_coordinates or coordinates
        start_longitude, start_latitude = position_coordinates[0]
        end_longitude, end_latitude = position_coordinates[-1]
        center_latitude = (
            sum(coord[1] for coord in position_coordinates)
            / len(position_coordinates)
        )
        center_longitude = (
            sum(coord[0] for coord in position_coordinates)
            / len(position_coordinates)
        )

        self._attributes = {
            "trip_id": trip_id or None,
            "source_type": source_type,
            "geometry_source": geometry_source,
            "direct_line": geometry_source == "direct",
            "osrm_match_status": match_status,
            "osrm_match_reason": match_reason,
            "route_incomplete": match_status in ("incomplete", "partial"),
            "point_count": len(display_coordinates),
            "raw_point_count": len(coordinates),
            "start_time": start_time,
            "end_time": end_time,
            "start_latitude": start_latitude,
            "start_longitude": start_longitude,
            "end_latitude": end_latitude,
            "end_longitude": end_longitude,
            # Home Assistant map-compatible position. Keep this on the route
            # start so map cards open at the beginning of the drive.
            "latitude": start_latitude,
            "longitude": start_longitude,
            # Preserve the previous geometric centre as explicit metadata.
            "center_latitude": center_latitude,
            "center_longitude": center_longitude,
            "osrm_distance_km": osrm_distance_km,
            "osrm_confidence": osrm_confidence,
            "osrm_matched_tracepoints": osrm_matched_tracepoints,
            "osrm_unmatched_tracepoints": osrm_unmatched_tracepoints,
            "geojson": geojson,
        }

    @property
    def available(self) -> bool:
        """Return whether a stored route is available."""

        return self._route is not None and bool(self._attributes)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return route metadata and the map-ready GeoJSON feature."""

        return {
            key: value
            for key, value in self._attributes.items()
            if value is not None
        }

    @property
    def device_info(self):
        """Return device information."""

        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogRouteHistorySensor(SensorEntity):
    """Expose all stored routes for the selected historical date."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _unrecorded_attributes = frozenset({"geojson"})
    _attr_translation_key = "route_history"
    _attr_unique_id = "ford_triplog_route_history"
    _attr_icon = "mdi:map-clock-outline"

    def __init__(
        self,
        coordinator,
        storage: FordTriplogRouteStorage | None,
        entry_id: str,
    ) -> None:
        self.coordinator = coordinator
        self.storage = storage
        self.entry_id = entry_id
        self._selected_date: str | None = None
        self._attr_native_value = None
        self._attributes: dict[str, Any] = {}

    @property
    def _selection_key(self) -> str:
        return f"route_history_selected_date_{self.entry_id}"

    async def async_added_to_hass(self) -> None:
        """Register this sensor for direct updates from the date select."""

        data = self.hass.data[DOMAIN][self.entry_id]
        data["route_history_sensor"] = self
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_VEHICLE_CONTEXT_UPDATED,
                self._handle_vehicle_context_update,
            )
        )

        self._selected_date = data.get(self._selection_key)
        _LOGGER.debug(
            "Route History initial date: %s",
            self._selected_date,
        )
        await self._async_refresh()

    @callback
    def _handle_vehicle_context_update(self, *_args: Any) -> None:
        """Refresh Route History when the dashboard vehicle changes."""

        self.hass.async_create_task(self._async_refresh_and_write())

    async def async_will_remove_from_hass(self) -> None:
        """Remove the shared sensor reference on unload."""

        data = self.hass.data.get(DOMAIN, {}).get(self.entry_id, {})
        if data.get("route_history_sensor") is self:
            data.pop("route_history_sensor", None)

    async def async_set_selected_date(self, selected_date: str | None) -> None:
        """Set the selected date and refresh the history immediately."""

        self._selected_date = selected_date
        _LOGGER.debug(
            "Route History direct date update to %s",
            selected_date,
        )
        await self._async_refresh()
        self.async_write_ha_state()

    async def _async_refresh_and_write(self) -> None:
        await self._async_refresh()
        self.async_write_ha_state()

    async def _async_refresh(self) -> None:
        if self.storage is None:
            self._attr_native_value = None
            self._attributes = {}
            return

        selected_date = self._selected_date
        if not selected_date:
            self._attr_native_value = None
            self._attributes = {}
            return

        routes = await self.storage.async_load_routes_for_date(selected_date)
        trip_ids = [
            str(route.get("trip_id"))
            for route in routes
            if route.get("trip_id")
        ]

        collection = await async_build_route_feature_collection(
            self.storage,
            trip_ids,
            journey_date=selected_date,
        )
        properties = collection.get("properties", {})

        _LOGGER.debug(
            "Route History loaded date=%s routes=%s osrm=%s raw=%s missing=%s",
            selected_date,
            properties.get("route_count", 0),
            properties.get("osrm_route_count", 0),
            properties.get("raw_route_count", 0),
            properties.get("missing_route_count", 0),
        )

        coordinates: list[list[float]] = []
        for feature in collection.get("features", []):
            coordinates.extend(geometry_coordinates(feature.get("geometry")))

        attrs = {
            "date": selected_date,
            "trip_ids": trip_ids,
            "route_count": properties.get("route_count", 0),
            "feature_count": properties.get("feature_count", 0),
            "direct_route_count": properties.get("direct_route_count", 0),
            "osrm_route_count": properties.get("osrm_route_count", 0),
            "raw_route_count": properties.get("raw_route_count", 0),
            "missing_route_count": properties.get("missing_route_count", 0),
            "missing_trip_ids": properties.get("missing_trip_ids", []),
            "geojson": collection,
        }

        if coordinates:
            start_longitude = float(coordinates[0][0])
            start_latitude = float(coordinates[0][1])
            end_longitude = float(coordinates[-1][0])
            end_latitude = float(coordinates[-1][1])
            center_latitude = (
                sum(float(c[1]) for c in coordinates) / len(coordinates)
            )
            center_longitude = (
                sum(float(c[0]) for c in coordinates) / len(coordinates)
            )

            attrs.update(
                {
                    "start_latitude": start_latitude,
                    "start_longitude": start_longitude,
                    "end_latitude": end_latitude,
                    "end_longitude": end_longitude,
                    # Home Assistant map-compatible position. For a day with
                    # multiple routes this is the start of the first route.
                    "latitude": start_latitude,
                    "longitude": start_longitude,
                    "center_latitude": center_latitude,
                    "center_longitude": center_longitude,
                }
            )

        self._attr_native_value = selected_date
        self._attributes = attrs

    @property
    def available(self) -> bool:
        return bool(self._attributes)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._attributes

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogSensorBase(SensorEntity):
    """Base sensor."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator, history, translations) -> None:
        self.coordinator = coordinator
        self.history = history
        self.translations = translations
        self._value = None


    async def async_added_to_hass(self) -> None:
        """Entity added to Home Assistant."""

        self.async_on_remove(
            self.coordinator.async_add_listener(
                self._handle_update
            )
        )

        await self.async_update()

    async def async_update(self) -> None:
        """Update the sensor from the shared history snapshot."""
        statistics, last_trip, last_charge = (
            await self.history.get_sensor_data()
        )

        self.update_values(
            statistics,
            last_trip,
            last_charge,
        )

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        pass
   
    def _handle_update(self) -> None:
        self.hass.async_create_task(self._async_handle_update())

    async def _async_handle_update(self) -> None:
        await self.async_update()
        self.async_write_ha_state()

    @property
    def native_value(self):
        return self._value

    @property
    def available(self):
        return self._value is not None

    @property
    def device_info(self):
        return {
            "identifiers": {
                (
                    DOMAIN,
                    "ford_triplog",
                )
            },
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogTopDaySensor(SensorEntity):
    """Expose the calendar day with the highest total Journey distance."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "top_day"
    _attr_unique_id = "ford_triplog_top_day"
    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:calendar-star"

    def __init__(
        self,
        journey_storage: FordTriplogJourneyStorage | None,
        route_storage: FordTriplogRouteStorage | None,
        database,
        read_backend,
        translations: dict[str, Any],
    ) -> None:
        self.journey_storage = journey_storage
        self.route_storage = route_storage
        self.database = database
        self.read_backend = read_backend
        self.translations = translations
        self._attr_native_value = None
        self._attributes: dict[str, Any] = {}
        self._top_date: str | None = None

    async def async_added_to_hass(self) -> None:
        """Load Top Day and refresh it after Journey changes."""

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LAST_JOURNEY_UPDATED,
                self._handle_journey_update,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_VEHICLE_CONTEXT_UPDATED,
                self._handle_journey_update,
            )
        )
        await self._async_refresh()

    @callback
    def _handle_journey_update(self, *_args: Any) -> None:
        """Schedule a Top Day refresh after Journey maintenance."""

        self.hass.async_create_task(self._async_refresh_and_write())

    async def _async_refresh_and_write(self) -> None:
        """Refresh and write Top Day."""

        await self._async_refresh()
        self.async_write_ha_state()

    @staticmethod
    def _optional_number(value: Any, digits: int = 2) -> float:
        try:
            return round(float(value or 0), digits)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _get(item: Any, key: str, default: Any = None) -> Any:
        if isinstance(item, dict):
            return item.get(key, default)
        return getattr(item, key, default)

    @staticmethod
    def _items(journey: Any) -> list[Any]:
        value = FordTriplogTopDaySensor._get(journey, "items", [])
        return list(value or [])

    @staticmethod
    def _compact_location(value: Any) -> str | None:
        if value is None:
            return None

        if isinstance(value, dict):
            road = (
                value.get("road")
                or value.get("pedestrian")
                or value.get("path")
                or value.get("amenity")
                or value.get("name")
            )
            house = value.get("house_number")
            postcode = value.get("postcode")
            city = (
                value.get("city")
                or value.get("town")
                or value.get("village")
                or value.get("municipality")
            )

            street = " ".join(
                str(part).strip()
                for part in (road, house)
                if part
            ).strip()
            postal_city = " ".join(
                str(part).strip()
                for part in (postcode, city)
                if part
            ).strip()

            parts = [
                part
                for part in (street or None, postal_city or None)
                if part
            ]
            if parts:
                return ", ".join(parts)

            value = value.get("display_name") or value.get("display")

        text = str(value or "").strip()
        if not text:
            return None

        parts = [part.strip() for part in text.split(",") if part.strip()]
        if len(parts) <= 3:
            return text

        postcode_index = next(
            (
                index
                for index, part in enumerate(parts)
                if part.isdigit() and 4 <= len(part) <= 5
            ),
            None,
        )

        if postcode_index is not None:
            postcode = parts[postcode_index]
            if len(parts) >= 3 and parts[0].isdigit():
                street = f"{parts[1]} {parts[0]}".strip()
                city = parts[2]
            else:
                street = parts[0]
                city = parts[1] if len(parts) > 1 else None

            postal_city = " ".join(
                part for part in (postcode, city) if part
            )
            return ", ".join(
                part for part in (street, postal_city) if part
            )

        return ", ".join(parts[:3])

    def _journey_start_location(self, journey) -> str | None:
        items = self._items(journey)
        first_item = items[0] if items else None

        if (
            first_item is not None
            and self._get(first_item, "item_type") == "trip"
        ):
            location = self._get(first_item, "start_location")
            compact = self._compact_location(location)
            if compact:
                return compact

            compact = self._compact_location(
                self._get(first_item, "start_address")
            )
            if compact:
                return compact

        return self._compact_location(
            self._get(journey, "start_address")
        )

    def _journey_end_location(self, journey) -> str | None:
        items = self._items(journey)
        last_item = items[-1] if items else None

        if last_item is not None:
            if self._get(last_item, "item_type") == "trip":
                compact = self._compact_location(
                    self._get(last_item, "end_location")
                )
                if compact:
                    return compact

                compact = self._compact_location(
                    self._get(last_item, "end_address")
                )
                if compact:
                    return compact
            else:
                compact = self._compact_location(
                    self._get(last_item, "location")
                )
                if compact:
                    return compact

                compact = self._compact_location(
                    self._get(last_item, "address")
                )
                if compact:
                    return compact

        return self._compact_location(
            self._get(journey, "end_address")
        )

    async def _route_summary(self, date_value: str) -> dict[str, Any]:
        if self.route_storage is None:
            return {
                "route_available": False,
                "route_count": 0,
                "route_trip_ids": [],
            }

        try:
            routes = await self.route_storage.async_load_routes_for_date(
                date_value
            )
        except (OSError, ValueError):
            routes = []

        trip_ids = [
            str(route.get("trip_id"))
            for route in routes
            if isinstance(route, dict) and route.get("trip_id")
        ]

        return {
            "route_available": bool(routes),
            "route_count": len(routes),
            "route_trip_ids": trip_ids,
        }

    async def _async_refresh(self) -> None:
        """Aggregate Journeys by day and expose the record day."""

        _LOGGER.debug("Top Day sensor read backend: sqlite")
        if self.database is None:
            _LOGGER.error("Top Day SQLite database is unavailable")
            journeys = []
        else:
            journeys = await self.database.load_top_day_journeys()
            _LOGGER.debug("Top Day sensor SQLite journeys loaded: %d", len(journeys))

        if not journeys:
            self._attr_native_value = None
            self._attributes = {}
            self._top_date = None
            return

        days: dict[str, dict[str, Any]] = {}

        for journey in journeys:
            items = self._items(journey)
            grouped: dict[str, list[Any]] = {}

            for item in items:
                date_value = _local_calendar_date(
                    self._get(item, "start_time")
                )
                if date_value:
                    grouped.setdefault(date_value, []).append(item)

            if not grouped:
                date_value = str(self._get(journey, "date", "")).strip()
                if not date_value:
                    continue
                grouped[date_value] = []

            for date_value, day_items in grouped.items():
                row = days.setdefault(
                    date_value,
                    {
                        "date": date_value,
                        "parts": [],
                        "distance_km": 0.0,
                        "total_duration_seconds": 0,
                        "driving_duration_seconds": 0,
                        "charging_duration_seconds": 0,
                        "journey_count": 0,
                        "trip_count": 0,
                        "charge_count": 0,
                        "energy_used_kwh": 0.0,
                        "energy_charged_kwh": 0.0,
                        "charging_cost_total": 0.0,
                        "journey_ids": [],
                        "trip_ids": [],
                        "charge_ids": [],
                        "currencies": set(),
                    },
                )

                journey_id = self._get(journey, "journey_id")
                if journey_id and journey_id not in row["journey_ids"]:
                    row["journey_ids"].append(journey_id)
                    row["journey_count"] += 1

                if not day_items:
                    row["distance_km"] += self._optional_number(
                        self._get(journey, "distance_km"), 3
                    )
                    row["total_duration_seconds"] += int(
                        self._get(journey, "total_duration_seconds", 0) or 0
                    )
                    row["driving_duration_seconds"] += int(
                        self._get(journey, "driving_duration_seconds", 0) or 0
                    )
                    row["charging_duration_seconds"] += int(
                        self._get(journey, "charging_duration_seconds", 0) or 0
                    )
                    row["trip_count"] += int(
                        self._get(journey, "trip_count", 0) or 0
                    )
                    row["charge_count"] += int(
                        self._get(journey, "charge_count", 0) or 0
                    )
                    row["energy_used_kwh"] += self._optional_number(
                        self._get(journey, "energy_used_kwh"), 3
                    )
                    row["energy_charged_kwh"] += self._optional_number(
                        self._get(journey, "energy_charged_kwh"), 3
                    )
                    row["charging_cost_total"] += self._optional_number(
                        self._get(journey, "charging_cost_total"), 3
                    )
                    row["trip_ids"].extend(
                        list(self._get(journey, "trip_ids", []) or [])
                    )
                    row["charge_ids"].extend(
                        list(self._get(journey, "charge_ids", []) or [])
                    )
                    currency = str(
                        self._get(journey, "currency", "")
                    ).strip().upper()
                    if currency:
                        row["currencies"].add(currency)
                    row["parts"].append(
                        {
                            "journey": journey,
                            "first_item": None,
                            "last_item": None,
                            "start_time": self._get(journey, "start_time"),
                            "end_time": self._get(journey, "end_time"),
                        }
                    )
                    continue

                day_items = sorted(
                    day_items,
                    key=lambda item: str(
                        self._get(item, "start_time", "") or ""
                    ),
                )
                first_item = day_items[0]
                last_item = day_items[-1]
                part_start = self._get(first_item, "start_time")
                part_end = self._get(last_item, "end_time")
                row["total_duration_seconds"] += _interval_seconds(
                    part_start, part_end
                )
                row["parts"].append(
                    {
                        "journey": journey,
                        "first_item": first_item,
                        "last_item": last_item,
                        "start_time": part_start,
                        "end_time": part_end,
                    }
                )

                for item in day_items:
                    item_type = (
                        self._get(item, "item_type")
                        or self._get(item, "type")
                    )
                    duration = int(
                        self._get(item, "duration_seconds", 0)
                        or _interval_seconds(
                            self._get(item, "start_time"),
                            self._get(item, "end_time"),
                        )
                    )
                    item_id = self._get(item, "item_id") or self._get(item, "id")

                    if item_type == "trip":
                        row["trip_count"] += 1
                        row["driving_duration_seconds"] += duration
                        row["distance_km"] += self._optional_number(
                            self._get(item, "distance_km"), 3
                        )
                        row["energy_used_kwh"] += self._optional_number(
                            self._get(item, "energy_kwh"), 3
                        )
                        if item_id:
                            row["trip_ids"].append(item_id)
                    elif item_type == "charge":
                        row["charge_count"] += 1
                        row["charging_duration_seconds"] += duration
                        row["energy_charged_kwh"] += self._optional_number(
                            self._get(item, "energy_kwh"), 3
                        )
                        row["charging_cost_total"] += self._optional_number(
                            self._get(item, "cost_total"), 3
                        )
                        if item_id:
                            row["charge_ids"].append(item_id)
                        currency = str(
                            self._get(item, "currency", "")
                        ).strip().upper()
                        if currency:
                            row["currencies"].add(currency)

        if not days:
            self._attr_native_value = None
            self._attributes = {}
            self._top_date = None
            return

        top = max(
            days.values(),
            key=lambda row: (
                row["distance_km"],
                row["driving_duration_seconds"],
            ),
        )

        top_parts = sorted(
            top["parts"],
            key=lambda part: (
                str(part.get("start_time") or ""),
                str(
                    self._get(part.get("journey"), "journey_id", "") or ""
                ),
            ),
        )
        first_part = top_parts[0]
        last_part = top_parts[-1]

        distance_km = round(top["distance_km"], 1)
        energy_used_kwh = round(top["energy_used_kwh"], 2)
        energy_charged_kwh = round(top["energy_charged_kwh"], 2)
        charging_cost_total = round(top["charging_cost_total"], 2)

        average_consumption = (
            round((energy_used_kwh / distance_km) * 100, 1)
            if distance_km > 0
            else 0.0
        )

        route_summary = await self._route_summary(top["date"])

        currencies = sorted(top["currencies"])
        currency = currencies[0] if len(currencies) == 1 else None

        self._top_date = top["date"]
        self._attr_native_value = distance_km

        self._attributes = {
            "date": top["date"],
            "distance_km": distance_km,
            "start_time": first_part.get("start_time"),
            "end_time": last_part.get("end_time"),
            "start_location": (
                self._compact_location(
                    self._get(first_part.get("first_item"), "start_location")
                )
                or self._compact_location(
                    self._get(first_part.get("first_item"), "start_address")
                )
                or self._journey_start_location(first_part["journey"])
            ),
            "end_location": (
                self._compact_location(
                    self._get(last_part.get("last_item"), "end_location")
                )
                or self._compact_location(
                    self._get(last_part.get("last_item"), "location")
                )
                or self._compact_location(
                    self._get(last_part.get("last_item"), "end_address")
                )
                or self._compact_location(
                    self._get(last_part.get("last_item"), "address")
                )
                or self._journey_end_location(last_part["journey"])
            ),
            "total_duration_seconds": top["total_duration_seconds"],
            "total_duration": format_duration(
                top["total_duration_seconds"]
            ),
            "driving_duration_seconds": top[
                "driving_duration_seconds"
            ],
            "driving_duration": format_duration(
                top["driving_duration_seconds"]
            ),
            "charging_duration_seconds": top[
                "charging_duration_seconds"
            ],
            "charging_duration": format_duration(
                top["charging_duration_seconds"]
            ),
            "journey_count": top["journey_count"],
            "trip_count": top["trip_count"],
            "charge_count": top["charge_count"],
            "energy_used_kwh": energy_used_kwh,
            "energy_charged_kwh": energy_charged_kwh,
            "average_consumption_kwh_100km": average_consumption,
            "charging_cost_total": charging_cost_total,
            "currency": currency,
            "journey_ids": top["journey_ids"],
            "trip_ids": top["trip_ids"],
            "charge_ids": top["charge_ids"],
            **route_summary,
        }

    @property
    def available(self) -> bool:
        return self._top_date is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self._attributes.items()
            if value is not None
        }

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogTopLocationsSensor(FordTriplogSensorBase):
    """Expose the most frequent trip departures and destinations."""

    _HOME_CODE = "__home__"
    _CLUSTER_RADIUS_M = 50.0
    _LOCATION_CACHE_TTL_S = 60.0
    _LOCATION_CACHE_MAX_ENTRIES = 2048

    _attr_translation_key = "top_locations"
    _attr_unique_id = "ford_triplog_top_locations"
    _attr_icon = "mdi:map-marker-multiple-outline"

    def __init__(
        self,
        coordinator,
        history,
        database,
        read_backend,
        translations,
    ) -> None:
        super().__init__(coordinator, history, translations)
        self.database = database
        self.read_backend = read_backend
        self._attributes: dict[str, Any] = {}

    @staticmethod
    def _distance_m(
        latitude_1: float,
        longitude_1: float,
        latitude_2: float,
        longitude_2: float,
    ) -> float:
        """Calculate distance between two coordinates in metres."""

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

    def _resolve_zone(
        self,
        latitude: Any,
        longitude: Any,
    ) -> tuple[str, str] | None:
        """Return stable zone key and display label for matching HA zone."""

        try:
            point_latitude = float(latitude)
            point_longitude = float(longitude)
        except (TypeError, ValueError):
            return None

        matching_zone = None
        matching_distance = None

        for state in self.hass.states.async_all("zone"):
            try:
                zone_latitude = float(state.attributes.get("latitude"))
                zone_longitude = float(state.attributes.get("longitude"))
                zone_radius = max(
                    0.0,
                    float(state.attributes.get("radius", 100)),
                )
            except (TypeError, ValueError):
                continue

            distance_m = self._distance_m(
                point_latitude,
                point_longitude,
                zone_latitude,
                zone_longitude,
            )

            if distance_m > zone_radius:
                continue

            if matching_distance is None or distance_m < matching_distance:
                matching_zone = state
                matching_distance = distance_m

        if matching_zone is None:
            return None

        if matching_zone.entity_id == "zone.home":
            return "zone:home", "Home"

        zone_name = str(
            matching_zone.attributes.get("friendly_name")
            or matching_zone.name
            or matching_zone.entity_id.split(".", 1)[-1]
        ).strip()

        if not zone_name:
            return None

        return f"zone:{matching_zone.entity_id}", zone_name

    def _is_home(
        self,
        latitude: Any,
        longitude: Any,
    ) -> bool:
        """Return whether coordinates resolve to zone.home."""

        zone = self._resolve_zone(latitude, longitude)
        return zone is not None and zone[0] == "zone:home"

    @staticmethod
    def _charging_site_label(site: dict[str, Any]) -> str | None:
        """Return the best human-readable charging-site label."""

        for key in ("name", "brand", "operator", "network"):
            value = site.get(key)
            if value is None:
                continue

            label = str(value).strip()
            if (
                label
                and label.casefold()
                not in {
                    "unknown",
                    "unsaved",
                    "none",
                    "null",
                    "n/a",
                    "not available",
                }
            ):
                return label

        return None

    async def _async_resolve_user_charging_site(
        self,
        latitude: Any,
        longitude: Any,
    ) -> tuple[str, str] | None:
        """Resolve the nearest matching custom charging location."""

        try:
            point_latitude = float(latitude)
            point_longitude = float(longitude)
        except (TypeError, ValueError):
            return None

        storage = getattr(
            self.coordinator,
            "user_charging_site_storage",
            None,
        )
        if storage is None:
            return None

        try:
            sites = await storage.async_load()
        except (OSError, ValueError):
            return None

        best_site: dict[str, Any] | None = None
        best_distance: float | None = None

        for site in sites:
            try:
                site_latitude = float(site["latitude"])
                site_longitude = float(site["longitude"])
                radius = float(site["radius"])
            except (KeyError, TypeError, ValueError):
                continue

            distance_m = self._distance_m(
                point_latitude,
                point_longitude,
                site_latitude,
                site_longitude,
            )

            if distance_m > radius:
                continue

            if best_distance is None or distance_m < best_distance:
                best_site = site
                best_distance = distance_m

        if best_site is None:
            return None

        label = self._charging_site_label(best_site)
        if not label:
            return None

        site_id = str(
            best_site.get("site_id")
            or f"{point_latitude:.6f},{point_longitude:.6f}"
        )
        return f"charging:user:{site_id}", label

    async def _async_resolve_osm_charging_site(
        self,
        latitude: Any,
        longitude: Any,
    ) -> tuple[str, str] | None:
        """Resolve the current OSM charging location using coordinator lookup."""

        try:
            point_latitude = float(latitude)
            point_longitude = float(longitude)
        except (TypeError, ValueError):
            return None

        lookup = getattr(
            self.coordinator,
            "charging_site_lookup",
            None,
        )
        if lookup is None:
            return None

        try:
            radius = float(
                getattr(
                    self.coordinator,
                    "charging_site_radius",
                    10,
                )
            )
        except (TypeError, ValueError):
            radius = 10.0

        try:
            site = await self.hass.async_add_executor_job(
                lookup.find,
                point_latitude,
                point_longitude,
                radius,
            )
        except (TypeError, ValueError):
            return None

        if not site:
            return None

        label = self._charging_site_label(site)
        if not label:
            return None

        site_id = str(
            site.get("site_id")
            or f"{point_latitude:.6f},{point_longitude:.6f}"
        )
        return f"charging:osm:{site_id}", label

    async def _async_resolve_known_location(
        self,
        latitude: Any,
        longitude: Any,
    ) -> tuple[str, str] | None:
        """Resolve zone or charging-site location by configured priority.

        Results are cached on the shared coordinator so Top Locations and
        Top Routes can reuse the same endpoint resolution. Cache entries are
        short-lived to avoid keeping zone or charging-site edits stale.
        """

        try:
            point_latitude = float(latitude)
            point_longitude = float(longitude)
        except (TypeError, ValueError):
            return None

        cache = getattr(
            self.coordinator,
            "_top_location_resolution_cache",
            None,
        )
        if not isinstance(cache, dict):
            cache = {}
            setattr(
                self.coordinator,
                "_top_location_resolution_cache",
                cache,
            )

        cache_key = (
            round(point_latitude, 5),
            round(point_longitude, 5),
        )
        now = time.monotonic()

        cached = cache.get(cache_key)
        if isinstance(cached, tuple) and len(cached) == 2:
            cached_at, cached_value = cached
            try:
                if now - float(cached_at) <= self._LOCATION_CACHE_TTL_S:
                    return cached_value
            except (TypeError, ValueError):
                pass
            cache.pop(cache_key, None)

        zone = self._resolve_zone(point_latitude, point_longitude)
        if zone is not None:
            zone_key, zone_label = zone
            result = (
                zone_key,
                self._HOME_CODE
                if zone_key == "zone:home"
                else zone_label,
            )
        else:
            result = await self._async_resolve_user_charging_site(
                point_latitude,
                point_longitude,
            )

            if result is None:
                result = await self._async_resolve_osm_charging_site(
                    point_latitude,
                    point_longitude,
                )

        if len(cache) >= self._LOCATION_CACHE_MAX_ENTRIES:
            oldest_key = min(
                cache,
                key=lambda key: cache[key][0]
                if isinstance(cache[key], tuple)
                and len(cache[key]) == 2
                else 0,
            )
            cache.pop(oldest_key, None)

        cache[cache_key] = (now, result)
        return result

    @staticmethod
    def _compact_location(value: Any) -> str | None:
        """Return a stable compact location label from stored address data."""

        if value is None:
            return None

        if isinstance(value, dict):
            road = (
                value.get("road")
                or value.get("pedestrian")
                or value.get("path")
                or value.get("amenity")
                or value.get("name")
            )
            house = value.get("house_number")
            postcode = value.get("postcode")
            city = (
                value.get("city")
                or value.get("town")
                or value.get("village")
                or value.get("municipality")
            )

            street = " ".join(
                str(part).strip()
                for part in (road, house)
                if part
            ).strip()
            postal_city = " ".join(
                str(part).strip()
                for part in (postcode, city)
                if part
            ).strip()

            parts = [
                part
                for part in (street or None, postal_city or None)
                if part
            ]
            if parts:
                return ", ".join(parts)

            value = value.get("display_name") or value.get("display")

        text = str(value or "").strip()
        if not text or text.upper() == "UNKNOWN":
            return None

        parts = [part.strip() for part in text.split(",") if part.strip()]
        if len(parts) <= 2:
            return text

        postcode_index = next(
            (
                index
                for index, part in enumerate(parts)
                if part.isdigit() and 4 <= len(part) <= 5
            ),
            None,
        )

        if postcode_index is not None:
            postcode = parts[postcode_index]

            if len(parts) >= 3 and parts[0].isdigit():
                street = f"{parts[1]} {parts[0]}".strip()
                city = parts[2]
            else:
                street = parts[0]
                city = parts[1] if len(parts) > 1 else None

            postal_city = " ".join(
                part for part in (postcode, city) if part
            )
            return ", ".join(
                part for part in (street, postal_city) if part
            )

        return ", ".join(parts[:2])

    @staticmethod
    def _label_score(label: str) -> tuple[int, int]:
        """Prefer richer labels, especially addresses containing a house number."""

        has_house_number = bool(re.search(r"\\b\\d+[A-Za-z]?\\b", label))
        return (1 if has_house_number else 0, len(label))

    async def _add_location(
        self,
        rows: dict[str, dict[str, Any]],
        *,
        latitude: Any,
        longitude: Any,
        address: Any,
        distance_km: float,
    ) -> bool:
        """Add one location, clustering primarily by GPS proximity."""

        known_location = await self._async_resolve_known_location(
            latitude,
            longitude,
        )
        if known_location is not None:
            location_key, location_label = known_location
            row = rows.setdefault(
                location_key,
                {
                    "label": location_label,
                    "trips": 0,
                    "distance_km": 0.0,
                    "latitude": None,
                    "longitude": None,
                },
            )
            row["trips"] += 1
            row["distance_km"] += distance_km
            return True

        label = self._compact_location(address)

        try:
            point_latitude = float(latitude)
            point_longitude = float(longitude)
            has_coordinates = True
        except (TypeError, ValueError):
            point_latitude = None
            point_longitude = None
            has_coordinates = False

        if has_coordinates:
            matching_key = None
            matching_distance = None

            for key, row in rows.items():
                if key in (self._HOME_CODE, "zone:home"):

                    continue

                row_latitude = row.get("latitude")
                row_longitude = row.get("longitude")
                if row_latitude is None or row_longitude is None:
                    continue

                distance_m = self._distance_m(
                    point_latitude,
                    point_longitude,
                    float(row_latitude),
                    float(row_longitude),
                )
                if (
                    distance_m <= self._CLUSTER_RADIUS_M
                    and (
                        matching_distance is None
                        or distance_m < matching_distance
                    )
                ):
                    matching_key = key
                    matching_distance = distance_m

            if matching_key is None:
                matching_key = (
                    f"gps:{point_latitude:.6f},{point_longitude:.6f}"
                )
                rows[matching_key] = {
                    "label": label,
                    "trips": 0,
                    "distance_km": 0.0,
                    "latitude": point_latitude,
                    "longitude": point_longitude,
                    "coordinate_count": 0,
                }

            row = rows[matching_key]

            coordinate_count = int(row.get("coordinate_count") or 0)
            if coordinate_count <= 0:
                row["latitude"] = point_latitude
                row["longitude"] = point_longitude
                row["coordinate_count"] = 1
            else:
                new_count = coordinate_count + 1
                row["latitude"] = (
                    float(row["latitude"]) * coordinate_count
                    + point_latitude
                ) / new_count
                row["longitude"] = (
                    float(row["longitude"]) * coordinate_count
                    + point_longitude
                ) / new_count
                row["coordinate_count"] = new_count

            if label:
                current_label = row.get("label")
                if (
                    not current_label
                    or self._label_score(label)
                    > self._label_score(str(current_label))
                ):
                    row["label"] = label

            row["trips"] += 1
            row["distance_km"] += distance_km
            return True

        if not label:
            return False

        key = f"address:{label.casefold()}"
        row = rows.setdefault(
            key,
            {
                "label": label,
                "trips": 0,
                "distance_km": 0.0,
                "latitude": None,
                "longitude": None,
            },
        )
        row["trips"] += 1
        row["distance_km"] += distance_km
        return True

    def _display_label(self, value: str) -> str:
        """Return stable language-neutral labels for sensor attributes."""

        if value == self._HOME_CODE:
            return "Home"
        return value

    @staticmethod
    def _rank_rows(
        rows: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Return Top 5 rows ordered by trip count and then distance."""

        ranked = [
            row
            for row in rows.values()
            if row.get("label")
        ]
        ranked.sort(
            key=lambda row: (
                int(row.get("trips") or 0),
                float(row.get("distance_km") or 0),
                str(row.get("label") or ""),
            ),
            reverse=True,
        )
        return ranked[:5]

    async def async_update(self) -> None:
        """Aggregate departures and destinations from the selected backend."""

        total_started = time.perf_counter()
        load_started = time.perf_counter()

        if self.database is None:
            _LOGGER.error("Top Locations SQLite database is unavailable")
            trips = []
        else:
            trips = await self.database.load_top_location_trips()

        load_elapsed = time.perf_counter() - load_started

        valid_trips = [
            trip
            for trip in trips
            if isinstance(trip, dict)
            and trip.get("include_in_statistics", True)
        ]

        if not valid_trips:
            self._value = None
            self._attributes = {}
            _LOGGER.debug(
                "Top Locations finished: loaded=%d valid=0 load=%.3fs total=%.3fs",
                len(trips),
                load_elapsed,
                time.perf_counter() - total_started,
            )
            return

        aggregation_started = time.perf_counter()

        departures: dict[str, dict[str, Any]] = {}
        destinations: dict[str, dict[str, Any]] = {}
        evaluated_departures = 0
        evaluated_destinations = 0

        for trip in valid_trips:
            try:
                distance_km = max(
                    0.0,
                    float(trip.get("distance_km") or 0),
                )
            except (TypeError, ValueError):
                distance_km = 0.0

            if await self._add_location(
                departures,
                latitude=trip.get("start_latitude"),
                longitude=trip.get("start_longitude"),
                address=trip.get("start_address"),
                distance_km=distance_km,
            ):
                evaluated_departures += 1

            if await self._add_location(
                destinations,
                latitude=trip.get("end_latitude"),
                longitude=trip.get("end_longitude"),
                address=trip.get("end_address"),
                distance_km=distance_km,
            ):
                evaluated_destinations += 1

        aggregation_elapsed = time.perf_counter() - aggregation_started
        ranking_started = time.perf_counter()

        top_departures = self._rank_rows(departures)
        top_destinations = self._rank_rows(destinations)

        display_departures = [
            {
                "location": self._display_label(str(row["label"])),
                "trips": int(row["trips"]),
                "distance_km": round(float(row["distance_km"]), 1),
            }
            for row in top_departures
        ]
        display_destinations = [
            {
                "location": self._display_label(str(row["label"])),
                "trips": int(row["trips"]),
                "distance_km": round(float(row["distance_km"]), 1),
            }
            for row in top_destinations
        ]

        self._value = len(valid_trips)
        self._attributes = {
            "top_departures": display_departures,
            "top_destinations": display_destinations,
            "trip_count": len(valid_trips),
            "evaluated_departures": evaluated_departures,
            "evaluated_destinations": evaluated_destinations,
        }

        ranking_elapsed = time.perf_counter() - ranking_started
        _LOGGER.debug(
            "Top Locations finished: loaded=%d valid=%d load=%.3fs "
            "aggregation=%.3fs ranking=%.3fs total=%.3fs",
            len(trips),
            len(valid_trips),
            load_elapsed,
            aggregation_elapsed,
            ranking_elapsed,
            time.perf_counter() - total_started,
        )

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        pass

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._attributes


class FordTriplogTopRoutesSensor(FordTriplogTopLocationsSensor):
    """Expose the most frequently driven directed routes."""

    _attr_translation_key = "top_routes"
    _attr_unique_id = "ford_triplog_top_routes"
    _attr_icon = "mdi:routes"

    def __init__(
        self,
        coordinator,
        history,
        database,
        read_backend,
        translations,
    ) -> None:
        super().__init__(
            coordinator,
            history,
            database,
            read_backend,
            translations,
        )
        self._attributes: dict[str, Any] = {}

    async def _cluster_endpoint(
        self,
        clusters: dict[str, dict[str, Any]],
        *,
        latitude: Any,
        longitude: Any,
        address: Any,
    ) -> tuple[str, str] | None:
        """Resolve one route endpoint using the Top Locations clustering rules."""

        known_location = await self._async_resolve_known_location(
            latitude,
            longitude,
        )
        if known_location is not None:
            location_key, location_label = known_location
            return (
                location_key,
                "Home"
                if location_key == "zone:home"
                else location_label,
            )

        label = self._compact_location(address)

        try:
            point_latitude = float(latitude)
            point_longitude = float(longitude)
            has_coordinates = True
        except (TypeError, ValueError):
            point_latitude = None
            point_longitude = None
            has_coordinates = False

        if has_coordinates:
            matching_key = None
            matching_distance = None

            for key, row in clusters.items():
                if key in (self._HOME_CODE, "zone:home"):

                    continue

                row_latitude = row.get("latitude")
                row_longitude = row.get("longitude")
                if row_latitude is None or row_longitude is None:
                    continue

                distance_m = self._distance_m(
                    point_latitude,
                    point_longitude,
                    float(row_latitude),
                    float(row_longitude),
                )

                if (
                    distance_m <= self._CLUSTER_RADIUS_M
                    and (
                        matching_distance is None
                        or distance_m < matching_distance
                    )
                ):
                    matching_key = key
                    matching_distance = distance_m

            if matching_key is None:
                matching_key = (
                    f"gps:{point_latitude:.6f},{point_longitude:.6f}"
                )
                clusters[matching_key] = {
                    "label": label,
                    "latitude": point_latitude,
                    "longitude": point_longitude,
                    "coordinate_count": 1,
                }
            else:
                row = clusters[matching_key]
                coordinate_count = int(row.get("coordinate_count") or 1)
                new_count = coordinate_count + 1
                row["latitude"] = (
                    float(row["latitude"]) * coordinate_count
                    + point_latitude
                ) / new_count
                row["longitude"] = (
                    float(row["longitude"]) * coordinate_count
                    + point_longitude
                ) / new_count
                row["coordinate_count"] = new_count

                if label:
                    current_label = row.get("label")
                    if (
                        not current_label
                        or self._label_score(label)
                        > self._label_score(str(current_label))
                    ):
                        row["label"] = label

            row = clusters[matching_key]
            if label:
                current_label = row.get("label")
                if (
                    not current_label
                    or self._label_score(label)
                    > self._label_score(str(current_label))
                ):
                    row["label"] = label

            display_label = row.get("label")
            if not display_label:
                return None

            return matching_key, str(display_label)

        if not label:
            return None

        key = f"address:{label.casefold()}"
        clusters.setdefault(
            key,
            {
                "label": label,
                "latitude": None,
                "longitude": None,
            },
        )
        return key, label

    async def async_update(self) -> None:
        """Aggregate the Top 5 directed routes from archived trips."""

        total_started = time.perf_counter()
        load_started = time.perf_counter()

        if self.database is None:
            _LOGGER.error("Top Routes SQLite database is unavailable")
            trips = []
        else:
            trips = await self.database.load_top_route_trips()

        load_elapsed = time.perf_counter() - load_started

        valid_trips = [
            trip
            for trip in trips
            if isinstance(trip, dict)
            and trip.get("include_in_statistics", True)
        ]

        if not valid_trips:
            self._value = None
            self._attributes = {}
            _LOGGER.debug(
                "Top Routes finished: loaded=%d valid=0 load=%.3fs total=%.3fs",
                len(trips),
                load_elapsed,
                time.perf_counter() - total_started,
            )
            return

        aggregation_started = time.perf_counter()

        endpoint_clusters: dict[str, dict[str, Any]] = {}
        routes: dict[tuple[str, str], dict[str, Any]] = {}
        evaluated_routes = 0

        for trip in valid_trips:
            start = await self._cluster_endpoint(
                endpoint_clusters,
                latitude=trip.get("start_latitude"),
                longitude=trip.get("start_longitude"),
                address=trip.get("start_address"),
            )
            end = await self._cluster_endpoint(
                endpoint_clusters,
                latitude=trip.get("end_latitude"),
                longitude=trip.get("end_longitude"),
                address=trip.get("end_address"),
            )

            if start is None or end is None:
                continue

            start_key, start_label = start
            end_key, end_label = end

            if start_key == end_key:
                continue

            try:
                distance_km = float(trip.get("distance_km"))
            except (TypeError, ValueError):
                distance_km = None

            consumption = trip.get("consumption_kwh_100km")
            try:
                consumption = float(consumption)
            except (TypeError, ValueError):
                consumption = None

            route_key = (start_key, end_key)
            row = routes.setdefault(
                route_key,
                {
                    "start": start_label,
                    "destination": end_label,
                    "trips": 0,
                    "distance_sum_km": 0.0,
                    "distance_count": 0,
                    "consumption_sum": 0.0,
                    "consumption_count": 0,
                },
            )

            row["start"] = (
                "Home"
                if start_key == "zone:home"
                else str(endpoint_clusters.get(start_key, {}).get("label") or start_label)
            )
            row["destination"] = (
                "Home"
                if end_key == "zone:home"
                else str(endpoint_clusters.get(end_key, {}).get("label") or end_label)
            )

            row["trips"] += 1

            if distance_km is not None and distance_km >= 0:
                row["distance_sum_km"] += distance_km
                row["distance_count"] += 1

            if (
                consumption is not None
                and distance_km is not None
                and distance_km >= 10.0
            ):
                row["consumption_sum"] += consumption
                row["consumption_count"] += 1

            evaluated_routes += 1

        aggregation_elapsed = time.perf_counter() - aggregation_started
        ranking_started = time.perf_counter()

        ranked = sorted(
            routes.values(),
            key=lambda row: (
                int(row.get("trips") or 0),
                int(row.get("distance_count") or 0),
                float(row.get("distance_sum_km") or 0),
            ),
            reverse=True,
        )[:5]

        top_routes = []
        for row in ranked:
            distance_count = int(row["distance_count"])
            consumption_count = int(row["consumption_count"])

            average_distance = (
                round(float(row["distance_sum_km"]) / distance_count, 1)
                if distance_count
                else None
            )
            average_consumption = (
                round(float(row["consumption_sum"]) / consumption_count, 1)
                if consumption_count
                else None
            )

            top_routes.append(
                {
                    "start": row["start"],
                    "destination": row["destination"],
                    "trips": int(row["trips"]),
                    "average_distance_km": average_distance,
                    "average_consumption_kwh_100km": average_consumption,
                    "consumption_trip_count": consumption_count,
                }
            )

        self._value = len(valid_trips)
        self._attributes = {
            "top_routes": top_routes,
            "trip_count": len(valid_trips),
            "evaluated_routes": evaluated_routes,
        }

        ranking_elapsed = time.perf_counter() - ranking_started
        _LOGGER.debug(
            "Top Routes finished: loaded=%d valid=%d load=%.3fs "
            "aggregation=%.3fs ranking=%.3fs total=%.3fs",
            len(trips),
            len(valid_trips),
            load_elapsed,
            aggregation_elapsed,
            ranking_elapsed,
            time.perf_counter() - total_started,
        )

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        pass

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._attributes


class FordTriplogTopChargingSensor(FordTriplogSensorBase):
    """Expose compact Top Charging statistics."""

    _HOME_CODE = "__home__"
    _UNKNOWN_CODE = "__unknown__"

    _attr_translation_key = "top_charging"
    _attr_unique_id = "ford_triplog_top_charging"
    _attr_icon = "mdi:ev-station"

    def __init__(
        self,
        coordinator,
        history,
        database,
        read_backend,
        translations,
    ) -> None:
        super().__init__(coordinator, history, translations)
        self.database = database
        self.read_backend = read_backend
        self._attributes: dict[str, Any] = {}

    @staticmethod
    def _number(value: Any, digits: int = 2) -> float:
        try:
            return round(float(value or 0), digits)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _distance_m(
        latitude_1: float,
        longitude_1: float,
        latitude_2: float,
        longitude_2: float,
    ) -> float:
        """Calculate distance between two coordinates in metres."""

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

    def _resolve_zone_name(
        self,
        charge: dict[str, Any],
    ) -> str | None:
        """Return the closest matching Home Assistant zone."""

        latitude = (
            charge.get("start_latitude")
            if charge.get("start_latitude") is not None
            else charge.get("end_latitude")
        )
        longitude = (
            charge.get("start_longitude")
            if charge.get("start_longitude") is not None
            else charge.get("end_longitude")
        )

        try:
            charge_latitude = float(latitude)
            charge_longitude = float(longitude)
        except (TypeError, ValueError):
            return None

        matching_zone: tuple[float, str] | None = None

        for zone_state in self.hass.states.async_all("zone"):
            zone_latitude = zone_state.attributes.get("latitude")
            zone_longitude = zone_state.attributes.get("longitude")
            zone_radius = zone_state.attributes.get("radius", 100)

            try:
                distance = self._distance_m(
                    charge_latitude,
                    charge_longitude,
                    float(zone_latitude),
                    float(zone_longitude),
                )
                radius = max(0.0, float(zone_radius))
            except (TypeError, ValueError):
                continue

            if distance > radius:
                continue

            zone_name = str(
                zone_state.attributes.get(
                    "friendly_name",
                    zone_state.name,
                )
            ).strip()

            if not zone_name:
                continue

            if matching_zone is None or distance < matching_zone[0]:
                matching_zone = (distance, zone_name)

        return matching_zone[1] if matching_zone else None

    def _is_home_zone(
        self,
        charge: dict[str, Any],
    ) -> bool:
        """Return whether the charge coordinates are inside zone.home."""

        home_zone = self.hass.states.get("zone.home")
        if home_zone is None:
            return False

        coordinates = self._charge_coordinates(charge)
        if coordinates is None:
            return False

        try:
            distance = self._distance_m(
                coordinates[0],
                coordinates[1],
                float(home_zone.attributes.get("latitude")),
                float(home_zone.attributes.get("longitude")),
            )
            radius = max(
                0.0,
                float(home_zone.attributes.get("radius", 100)),
            )
        except (TypeError, ValueError):
            return False

        return distance <= radius

    def _display_special_label(self, value: str) -> str:
        """Translate language-neutral special Top Charging labels."""

        if value == self._HOME_CODE:
            return self.translations.get("charging_site_home", "Home")
        if value == self._UNKNOWN_CODE:
            return self.translations.get("unknown", "Unknown")
        return value

    @staticmethod
    def _compact_address(value: Any) -> str | None:
        """Return street/POI, postal code and city for dashboard output."""

        if value is None:
            return None

        if isinstance(value, dict):
            road = (
                value.get("road")
                or value.get("pedestrian")
                or value.get("path")
                or value.get("amenity")
                or value.get("name")
            )
            house = value.get("house_number")
            postcode = value.get("postcode")
            city = (
                value.get("city")
                or value.get("town")
                or value.get("village")
                or value.get("municipality")
            )

            street = " ".join(
                str(part).strip()
                for part in (road, house)
                if part
            ).strip()

            postal_city = " ".join(
                str(part).strip()
                for part in (postcode, city)
                if part
            ).strip()

            parts = [
                part
                for part in (
                    street or None,
                    postal_city or None,
                )
                if part
            ]
            if parts:
                return ", ".join(parts)

            value = (
                value.get("display_name")
                or value.get("display")
            )

        text = str(value or "").strip()
        if not text:
            return None

        parts = [part.strip() for part in text.split(",") if part.strip()]
        if len(parts) <= 3:
            return text

        postcode_index = next(
            (
                index
                for index, part in enumerate(parts)
                if part.isdigit() and 4 <= len(part) <= 5
            ),
            None,
        )

        if postcode_index is not None:
            postcode = parts[postcode_index]

            if len(parts) >= 3 and parts[0].isdigit():
                street = f"{parts[1]} {parts[0]}".strip()
                city = parts[2]
            else:
                street = parts[0]
                city = parts[1] if len(parts) > 1 else None

            postal_city = " ".join(
                part for part in (postcode, city) if part
            )
            return ", ".join(
                part for part in (street, postal_city) if part
            )

        return ", ".join(parts[:3])

    @staticmethod
    def _charge_coordinates(
        charge: dict[str, Any],
    ) -> tuple[float, float] | None:
        """Return end coordinates first, then start coordinates."""

        for latitude_key, longitude_key in (
            ("end_latitude", "end_longitude"),
            ("start_latitude", "start_longitude"),
        ):
            latitude = charge.get(latitude_key)
            longitude = charge.get(longitude_key)

            if latitude is None or longitude is None:
                continue

            try:
                return float(latitude), float(longitude)
            except (TypeError, ValueError):
                continue

        return None

    async def _async_match_current_user_site(
        self,
        charge: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Re-match one historic charge against current user sites."""

        coordinates = self._charge_coordinates(charge)
        if coordinates is None:
            return None

        storage = getattr(
            self.coordinator,
            "user_charging_site_storage",
            None,
        )
        if storage is None:
            return None

        try:
            sites = await storage.async_load()
        except (OSError, ValueError):
            return None

        best_site: dict[str, Any] | None = None
        best_distance: float | None = None

        for site in sites:
            try:
                distance = self._distance_m(
                    coordinates[0],
                    coordinates[1],
                    float(site["latitude"]),
                    float(site["longitude"]),
                )
                radius = float(site["radius"])
            except (KeyError, TypeError, ValueError):
                continue

            if distance > radius:
                continue

            if best_distance is None or distance < best_distance:
                best_site = site
                best_distance = distance

        if best_site is None:
            return None

        return {
            "source": "user",
            "site_id": best_site.get("site_id"),
            "name": best_site.get("name"),
            "brand": best_site.get("brand"),
            "operator": best_site.get("operator"),
            "network": best_site.get("network"),
            "distance_m": (
                round(best_distance, 1)
                if best_distance is not None
                else None
            ),
        }

    async def _async_match_current_osm_site(
        self,
        charge: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Re-match one historic charge against the current OSM database."""

        coordinates = self._charge_coordinates(charge)
        if coordinates is None:
            return None

        lookup = getattr(
            self.coordinator,
            "charging_site_lookup",
            None,
        )
        if lookup is None:
            return None

        radius = float(
            getattr(
                self.coordinator,
                "charging_site_radius",
                10,
            )
        )

        try:
            site = await self.hass.async_add_executor_job(
                lookup.find,
                coordinates[0],
                coordinates[1],
                radius,
            )
        except (TypeError, ValueError):
            return None

        if not site:
            return None

        return {
            "source": "osm",
            "site_id": site.get("site_id"),
            "name": site.get("name"),
            "brand": site.get("brand"),
            "operator": site.get("operator"),
            "network": site.get("network"),
            "distance_m": site.get("distance_m"),
        }

    @staticmethod
    def _provider_from_site(
        site: dict[str, Any] | None,
    ) -> str | None:
        """Return the best provider label from a current site match."""

        if not site:
            return None

        for key in ("brand", "operator", "network"):
            value = site.get(key)
            if (
                value
                and str(value).strip()
                and str(value).strip().upper() != "UNKNOWN"
            ):
                return str(value).strip()

        return None

    @staticmethod
    def _location_from_site(
        site: dict[str, Any] | None,
    ) -> str | None:
        """Return the best location label from a current site match."""

        if not site:
            return None

        for key in ("name", "brand", "operator", "network"):
            value = site.get(key)
            if (
                value
                and str(value).strip()
                and str(value).strip().upper() != "UNKNOWN"
            ):
                return str(value).strip()

        return None

    def _charge_provider(self, charge: dict[str, Any]) -> str:
        """Return the best available charging provider label."""

        zone_name = self._resolve_zone_name(charge)
        cost_source = str(charge.get("cost_source") or "").strip().lower()

        if cost_source == "home_tariff" or self._is_home_zone(charge):
            return self._HOME_CODE

        for key in (
            "charging_site_brand",
            "charging_site_operator",
            "charging_site_network",
            "provider",
            "charging_provider",
            "operator",
            "network",
            "tariff_provider",
        ):
            value = charge.get(key)
            if (
                value
                and str(value).strip()
                and str(value).strip().upper() != "UNKNOWN"
            ):
                return str(value).strip()

        if zone_name:
            return zone_name

        return self._UNKNOWN_CODE

    def _charge_location(self, charge: dict[str, Any]) -> str:
        """Return the best available compact charging location."""

        zone_name = self._resolve_zone_name(charge)
        if zone_name:
            return zone_name

        for key in (
            "charging_site_name",
            "location",
            "charging_location",
            "site_name",
            "station_name",
            "display_location",
        ):
            value = charge.get(key)
            if (
                value
                and str(value).strip()
                and str(value).strip().upper() != "UNKNOWN"
            ):
                return str(value).strip()

        address = charge.get("start_address") or charge.get("address")
        compact = self._compact_address(address)
        if compact:
            return compact

        for key in (
            "charging_site_brand",
            "charging_site_operator",
            "charging_site_network",
        ):
            value = charge.get(key)
            if (
                value
                and str(value).strip()
                and str(value).strip().upper() != "UNKNOWN"
            ):
                return str(value).strip()

        return self._UNKNOWN_CODE

    @classmethod
    def _energy_kwh(cls, charge: dict[str, Any]) -> float:
        for key in (
            "energy_added_kwh",
            "energy_kwh",
            "charged_energy_kwh",
            "energy_charged_kwh",
        ):
            if charge.get(key) is not None:
                return cls._number(charge.get(key), 3)

        return 0.0

    @classmethod
    def _total_cost(cls, charge: dict[str, Any]) -> float:
        for key in (
            "total_cost",
            "cost_total",
            "charging_cost",
            "cost",
        ):
            if charge.get(key) is not None:
                return cls._number(charge.get(key), 2)

        return 0.0

    @classmethod
    def _price_per_kwh(cls, charge: dict[str, Any]) -> float:
        for key in (
            "energy_price_per_kwh",
            "effective_price_per_kwh",
            "price_per_kwh",
            "cost_per_kwh",
            "tariff_per_kwh",
        ):
            if charge.get(key) is not None:
                return cls._number(charge.get(key), 4)

        energy = cls._energy_kwh(charge)
        cost = cls._total_cost(charge)
        return round(cost / energy, 4) if energy > 0 else 0.0

    @staticmethod
    def _charge_id(charge: dict[str, Any]) -> Any:
        return (
            charge.get("charge_id")
            or charge.get("id")
            or charge.get("session_id")
        )

    async def async_added_to_hass(self) -> None:
        """Register the existing coordinator listener and load Top Charging."""

        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CHARGE_DATA_UPDATED,
                self._handle_charge_data_updated,
            )
        )

    def _handle_charge_data_updated(self, *_args: Any) -> None:
        """Schedule an immediate Top Charging archive refresh thread-safely."""

        self.hass.add_job(self._async_handle_charge_data_updated)

    async def _async_handle_charge_data_updated(self) -> None:
        """Reload charge archive and publish the new Top Charging state."""

        await self._async_refresh_top_charging()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        """Refresh Top Charging directly from the charging archive."""

        await self._async_refresh_top_charging()

    async def _async_refresh_top_charging(self) -> None:
        """Aggregate archived charging sessions."""

        if self.database is None:
            _LOGGER.error("Top Charging SQLite database is unavailable")
            charges = []
        else:
            charges = await self.database.load_top_charging_charges()

        valid_charges = [
            charge
            for charge in charges
            if charge.get("include_in_statistics", True)
        ]

        if not valid_charges:
            self._value = None
            self._attributes = {}
            return

        providers: dict[str, dict[str, Any]] = {}
        locations: dict[str, dict[str, Any]] = {}
        largest: dict[str, Any] | None = None
        largest_energy = -1.0
        unknown_provider_sessions = 0
        unknown_provider_energy = 0.0
        unknown_provider_cost = 0.0

        for charge in valid_charges:
            zone_name = self._resolve_zone_name(charge)
            cost_source = str(
                charge.get("cost_source") or ""
            ).strip().lower()

            current_site = None

            is_home = (
                cost_source == "home_tariff"
                or self._is_home_zone(charge)
            )

            if is_home:
                provider = self._HOME_CODE
                location = self._HOME_CODE
            else:
                current_site = await self._async_match_current_user_site(
                    charge
                )

                if current_site is None:
                    current_site = await self._async_match_current_osm_site(
                        charge
                    )

                provider = (
                    self._provider_from_site(current_site)
                    or self._charge_provider(charge)
                )
                location = (
                    self._location_from_site(current_site)
                    or self._charge_location(charge)
                )

            energy = self._energy_kwh(charge)
            cost = self._total_cost(charge)

            if provider == self._UNKNOWN_CODE:
                unknown_provider_sessions += 1
                unknown_provider_energy += energy
                unknown_provider_cost += cost

            provider_row = providers.setdefault(
                provider,
                {
                    "provider": provider,
                    "sessions": 0,
                    "energy_kwh": 0.0,
                    "total_cost": 0.0,
                },
            )
            provider_row["sessions"] += 1
            provider_row["energy_kwh"] += energy
            provider_row["total_cost"] += cost

            location_row = locations.setdefault(
                location,
                {
                    "location": location,
                    "provider": provider,
                    "sessions": 0,
                    "energy_kwh": 0.0,
                    "total_cost": 0.0,
                },
            )
            if (
                location_row.get("provider") == self._UNKNOWN_CODE
                and provider != self._UNKNOWN_CODE
            ):
                location_row["provider"] = provider

            location_row["sessions"] += 1
            location_row["energy_kwh"] += energy
            location_row["total_cost"] += cost

            if energy > largest_energy:
                largest_energy = energy
                largest = {
                    "charge_id": self._charge_id(charge),
                    "provider": provider,
                    "location": location,
                    "location_source": (
                        current_site.get("source")
                        if current_site is not None
                        else ("home" if is_home else "historic")
                    ),
                    "start_time": charge.get("start_time"),
                    "end_time": charge.get("end_time"),
                    "energy_kwh": round(energy, 2),
                    "price_per_kwh": self._price_per_kwh(charge),
                    "total_cost": round(cost, 2),
                    "currency": charge.get("currency"),
                }

        provider_rows = []
        for row in providers.values():
            energy = row["energy_kwh"]
            cost = row["total_cost"]
            provider_rows.append(
                {
                    "provider": row["provider"],
                    "sessions": row["sessions"],
                    "energy_kwh": round(energy, 2),
                    "total_cost": round(cost, 2),
                    "avg_price_per_kwh": (
                        round(cost / energy, 4)
                        if energy > 0
                        else 0.0
                    ),
                }
            )

        provider_rows = [
            row
            for row in provider_rows
            if row["provider"] != self._UNKNOWN_CODE
        ]

        provider_rows.sort(
            key=lambda row: (
                row["sessions"],
                row["energy_kwh"],
            ),
            reverse=True,
        )

        location_rows = []
        for row in locations.values():
            energy = row["energy_kwh"]
            cost = row["total_cost"]
            location_rows.append(
                {
                    "location": row["location"],
                    "provider": row["provider"],
                    "sessions": row["sessions"],
                    "energy_kwh": round(energy, 2),
                    "total_cost": round(cost, 2),
                }
            )

        location_rows.sort(
            key=lambda row: (
                row["sessions"],
                row["energy_kwh"],
            ),
            reverse=True,
        )

        top_providers = provider_rows[:5]
        top_locations = location_rows[:5]

        display_top_providers = [
            {
                **row,
                "provider": self._display_special_label(
                    str(row.get("provider") or "")
                ),
            }
            for row in top_providers
        ]
        display_top_locations = [
            {
                **row,
                "location": self._display_special_label(
                    str(row.get("location") or "")
                ),
                "provider": self._display_special_label(
                    str(row.get("provider") or "")
                ),
            }
            for row in top_locations
        ]
        display_largest = (
            {
                **largest,
                "provider": self._display_special_label(
                    str(largest.get("provider") or "")
                ),
                "location": self._display_special_label(
                    str(largest.get("location") or "")
                ),
            }
            if largest is not None
            else None
        )

        self._value = (
            display_top_providers[0]["provider"]
            if display_top_providers
            else None
        )
        self._attributes = {
            "top_providers": display_top_providers,
            "top_locations": display_top_locations,
            "largest_session": display_largest,
            "session_count": len(valid_charges),
            "unknown_provider_sessions": unknown_provider_sessions,
            "unknown_provider_energy_kwh": round(
                unknown_provider_energy,
                2,
            ),
            "unknown_provider_total_cost": round(
                unknown_provider_cost,
                2,
            ),
        }

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        pass

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._attributes


class FordTriplogTopJourneySensor(SensorEntity):
    """Expose the longest archived completed Journey."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "top_journey"
    _attr_unique_id = "ford_triplog_top_journey"
    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:trophy-variant-outline"

    def __init__(
        self,
        storage: FordTriplogJourneyStorage | None,
        database,
        read_backend,
        translations: dict[str, str],
    ) -> None:
        self.storage = storage
        self.database = database
        self.read_backend = read_backend
        self.translations = translations
        self._journey = None
        self._attr_native_value = None
        self._attributes: dict[str, Any] = {}

    async def async_added_to_hass(self) -> None:
        """Load the record and refresh it when Journey data changes."""

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LAST_JOURNEY_UPDATED,
                self._handle_journey_update,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_VEHICLE_CONTEXT_UPDATED,
                self._handle_journey_update,
            )
        )
        await self._async_refresh()

    @callback
    def _handle_journey_update(self, *_args: Any) -> None:
        """Schedule a refresh after Journey data changes."""

        self.hass.async_create_task(self._async_refresh_and_write())

    async def _async_refresh_and_write(self) -> None:
        """Refresh Top Journey and write the entity state."""

        await self._async_refresh()
        self.async_write_ha_state()

    @staticmethod
    def _short_address(value: Any) -> str | None:
        """Return a compact display address."""

        if value is None:
            return None

        if isinstance(value, dict):
            return format_address_short(value) or None

        text = str(value).strip()
        if not text:
            return None

        parts = [part.strip() for part in text.split(",") if part.strip()]
        if len(parts) <= 3:
            return text

        postal_index = next(
            (
                index
                for index, part in enumerate(parts)
                if any(char.isdigit() for char in part)
                and 3 <= len(part) <= 12
            ),
            None,
        )

        if postal_index is not None and postal_index > 0:
            street_or_poi = parts[0]
            city = parts[1] if len(parts) > 1 else None
            postal = parts[postal_index]

            compact = [street_or_poi]
            if postal:
                compact.append(postal)
            if city and city != postal:
                compact.append(city)

            return ", ".join(compact)

        return ", ".join(parts[:3])

    @staticmethod
    def _optional_number(
        value: Any,
        digits: int = 1,
    ) -> float | None:
        """Return a rounded optional number."""

        if value is None:
            return None

        try:
            return round(float(value), digits)
        except (TypeError, ValueError):
            return None

    async def _async_refresh(self) -> None:
        """Find and expose the longest archived Journey."""

        if self.database is None:
            _LOGGER.error("Top Journey SQLite database is unavailable")
            journey = None
        else:
            journey = await self.database.load_top_journey()

        if journey is None:
            self._journey = None
            self._attr_native_value = None
            self._attributes = {}
            return

        if isinstance(journey, dict):
            def get_value(key: str, default: Any = None) -> Any:
                return journey.get(key, default)

            items = journey.get("items") or []
            distance_km = self._optional_number(
                get_value("distance_km"),
                1,
            ) or 0.0
            journey_id = get_value("journey_id")
            date = get_value("date")
            start_time = get_value("start_time")
            end_time = get_value("end_time")
            start_address = get_value("start_address")
            end_address = get_value("end_address")
            trip_count = get_value("trip_count")
            charge_count = get_value("charge_count")
            total_duration_seconds = int(
                get_value("total_duration_seconds", 0) or 0
            )
            driving_duration_seconds = int(
                get_value("driving_duration_seconds", 0) or 0
            )
            charging_duration_seconds = int(
                get_value("charging_duration_seconds", 0) or 0
            )
            energy_used_kwh = get_value("energy_used_kwh")
            energy_charged_kwh = get_value("energy_charged_kwh")
            average_consumption = get_value(
                "average_consumption_kwh_100km"
            )
            charging_cost_total = get_value("charging_cost_total")
            average_charging_price = get_value(
                "average_charging_price_per_kwh"
            )
            currency = get_value("currency")
        else:
            items = list(journey.items)
            distance_km = round(
                float(journey.distance_km or 0),
                1,
            )
            journey_id = journey.journey_id
            date = journey.date
            start_time = journey.start_time
            end_time = journey.end_time
            start_address = journey.start_address
            end_address = journey.end_address
            trip_count = journey.trip_count
            charge_count = journey.charge_count
            total_duration_seconds = int(
                journey.total_duration_seconds or 0
            )
            driving_duration_seconds = int(
                journey.driving_duration_seconds or 0
            )
            charging_duration_seconds = int(
                journey.charging_duration_seconds or 0
            )
            energy_used_kwh = journey.energy_used_kwh
            energy_charged_kwh = journey.energy_charged_kwh
            average_consumption = journey.average_consumption_kwh_100km
            charging_cost_total = journey.charging_cost_total
            average_charging_price = journey.average_charging_price_per_kwh
            currency = journey.currency

        if distance_km <= 0:
            self._journey = None
            self._attr_native_value = None
            self._attributes = {}
            return

        first_item = items[0] if items else None
        last_item = items[-1] if items else None

        def item_value(item: Any, key: str) -> Any:
            if isinstance(item, dict):
                return item.get(key)
            return getattr(item, key, None)

        start_location = (
            item_value(first_item, "start_location")
            if item_value(first_item, "type") == "trip"
            or item_value(first_item, "item_type") == "trip"
            else None
        ) or self._short_address(start_address)

        if (
            last_item is not None
            and (
                item_value(last_item, "type") == "trip"
                or item_value(last_item, "item_type") == "trip"
            )
        ):
            end_location = (
                item_value(last_item, "end_location")
                or self._short_address(
                    item_value(last_item, "end_address")
                )
                or self._short_address(end_address)
            )
        elif last_item is not None:
            end_location = (
                item_value(last_item, "location")
                or self._short_address(
                    item_value(last_item, "address")
                )
                or self._short_address(end_address)
            )
        else:
            end_location = self._short_address(end_address)

        self._journey = journey
        self._attr_native_value = distance_km

        attributes = {
            "journey_id": journey_id,
            "date": date,
            "distance_km": distance_km,
            "start_time": start_time,
            "end_time": end_time,
            "start_location": start_location,
            "end_location": end_location,
            "total_duration_seconds": total_duration_seconds,
            "total_duration": format_duration(
                total_duration_seconds
            ),
            "driving_duration_seconds": driving_duration_seconds,
            "driving_duration": format_duration(
                driving_duration_seconds
            ),
            "charging_duration_seconds": charging_duration_seconds,
            "charging_duration": format_duration(
                charging_duration_seconds
            ),
            "trip_count": trip_count,
            "charge_count": charge_count,
            "energy_used_kwh": self._optional_number(
                energy_used_kwh,
                2,
            ),
            "energy_charged_kwh": self._optional_number(
                energy_charged_kwh,
                2,
            ),
            "average_consumption_kwh_100km": self._optional_number(
                average_consumption,
                1,
            ),
            "charging_cost_total": self._optional_number(
                charging_cost_total,
                2,
            ),
            "average_charging_price_per_kwh": self._optional_number(
                average_charging_price,
                4,
            ),
            "currency": currency,
        }

        self._attributes = {
            key: value
            for key, value in attributes.items()
            if value is not None
        }

    @property
    def available(self) -> bool:
        """Return whether Top Journey data is available."""

        return self._journey is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return dashboard-ready Top Journey details."""

        return self._attributes

    @property
    def device_info(self):
        """Return device information."""

        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogTopTripSensor(FordTriplogSensorBase):
    """Expose the longest recorded trip as one compact statistics sensor."""

    _attr_translation_key = "top_trip"
    _attr_unique_id = "ford_triplog_top_trip"
    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:trophy-outline"

    def __init__(
        self,
        coordinator,
        history,
        database,
        read_backend,
        translations,
    ) -> None:
        super().__init__(coordinator, history, translations)
        self.database = database
        self.read_backend = read_backend
        self._top_trip: dict[str, Any] | None = None
        self._statistics_initialized = False

    async def async_update(self) -> None:
        """Load Top Trip from the selected backend."""

        if self.database is None:
            _LOGGER.error("Top Trip SQLite database is unavailable")
            self._top_trip = None
        else:
            self._top_trip = await self.database.load_top_trip()

        if not self._top_trip:
            self._value = None
            return

        try:
            self._value = round(float(self._top_trip.get("distance_km")), 1)
        except (TypeError, ValueError):
            self._value = None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return dashboard-ready details of the longest trip."""

        if not self._top_trip:
            return {}

        trip = self._top_trip
        duration_seconds = int(trip.get("duration_seconds") or 0)

        start_address = format_address_short(trip.get("start_address"))
        end_address = format_address_short(trip.get("end_address"))

        attributes = {
            "trip_id": trip.get("trip_id"),
            "distance_km": trip.get("distance_km"),
            "duration_seconds": duration_seconds,
            "duration": format_duration(duration_seconds),
            "start_time": trip.get("start_time"),
            "end_time": trip.get("end_time"),
            "start_location": start_address,
            "end_location": end_address,
            "energy_used_kwh": trip.get("energy_used_kwh"),
            "consumption_kwh_100km": trip.get(
                "consumption_kwh_100km"
            ),
        }

        return {
            key: value
            for key, value in attributes.items()
            if value is not None
        }


class FordTriplogTripCountSensor(FordTriplogSensorBase):
    _attr_translation_key = "trip_count"
    _attr_unique_id = "ford_triplog_trip_count"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = ICON_TRIP_COUNT

    def __init__(
        self,
        coordinator,
        history,
        translations,
        read_backend,
    ) -> None:
        super().__init__(coordinator, history, translations)
        self.read_backend = read_backend

    def update_values(self, statistics, last_trip, last_charge):
        self._value = statistics.get("trip_count", 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "read_backend": self.read_backend,
        }


class FordTriplogDistanceSensor(FordTriplogSensorBase):
    _attr_translation_key = "total_distance"
    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_unique_id = "ford_triplog_total_distance"
    _attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 1
    _attr_icon = ICON_DISTANCE

    def update_values(self, statistics, last_trip,last_charge):
        self._value = statistics.get("total_distance_km", 0)


class FordTriplogTotalEnergySensor(FordTriplogSensorBase):
    """Total net energy used, including recuperation."""

    _attr_translation_key = "total_energy_used"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_unique_id = "ford_triplog_total_energy"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    # Net trip energy can decrease after a recuperation-heavy trip.
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:lightning-bolt"

    def update_values(self, statistics, last_trip,last_charge):
        self._value = statistics.get("total_energy_used_kwh", 0)


class FordTriplogAverageConsumptionSensor(FordTriplogSensorBase):
    """Average consumption over all trips."""

    _attr_translation_key = "average_consumption"
    _attr_unique_id = "ford_triplog_average_consumption"
    _attr_native_unit_of_measurement = "kWh/100 km"
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:chart-line"

    def update_values(self, statistics, last_trip,last_charge):
        distance = statistics.get("total_distance_km", 0)
        energy = statistics.get("total_energy_used_kwh", 0)

        if distance > 0:
            self._value = round((energy / distance) * 100, 1)
        else:
            self._value = None


class FordTriplogDurationSensor(FordTriplogSensorBase):
    _attr_translation_key = "total_duration"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_unique_id = "ford_triplog_total_duration"
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 0
    _attr_icon = ICON_DURATION

    def update_values(self, statistics, last_trip,last_charge):
        self._value = statistics.get("total_duration_seconds", 0)
       
class FordTriplogDurationFormattedSensor(FordTriplogSensorBase):
    """Formatted total driving time."""

    _attr_translation_key = "total_driving_time"
    _attr_unique_id = "ford_triplog_total_duration_formatted"
    _attr_icon = ICON_DRIVING_TIME

    def update_values(self, statistics, last_trip,last_charge):
        self._value = format_duration(
            statistics.get("total_duration_seconds")
        )


class FordTriplogLastDistanceSensor(FordTriplogSensorBase):
    _attr_translation_key = "last_distance"
    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_unique_id = "ford_triplog_last_trip_distance"
    _attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:map-marker-distance"

    def update_values(self, statistics, last_trip,last_charge):
        self._value = last_trip.get("distance_km") if last_trip else None

class FordTriplogLastConsumptionSensor(FordTriplogSensorBase):
    """Energy used during the last trip."""
    _attr_translation_key = "last_energy_used"
    _attr_unique_id = "ford_triplog_last_trip_consumption"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:lightning-bolt"

    def update_values(self, statistics, last_trip,last_charge):
        self._value = (
            last_trip.get("energy_used_kwh")
            if last_trip
            else None
        )        

class FordTriplogLastEfficiencySensor(FordTriplogSensorBase):
    """Average consumption of the last trip."""

    _attr_translation_key = "last_consumption"
    _attr_unique_id = "ford_triplog_last_trip_efficiency"
    _attr_native_unit_of_measurement = "kWh/100 km"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:speedometer"

    def update_values(self, statistics, last_trip,last_charge):
        self._value = (
            last_trip.get("consumption_kwh_100km")
            if last_trip
            else None
        )

class FordTriplogLastAverageSpeedSensor(FordTriplogSensorBase):
    """Average speed of the last trip."""

    _attr_translation_key = "last_average_speed"
    _attr_device_class = SensorDeviceClass.SPEED
    _attr_unique_id = "ford_triplog_last_trip_average_speed"
    _attr_native_unit_of_measurement = UnitOfSpeed.KILOMETERS_PER_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:speedometer-medium"

    def update_values(self, statistics, last_trip,last_charge):
        self._value = (
            last_trip.get("average_speed_kmh")
            if last_trip
            else None
        )

class FordTriplogLastDurationSensor(FordTriplogSensorBase):
    _attr_translation_key = "last_duration"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_unique_id = "ford_triplog_last_trip_duration"
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:clock-outline"

    def update_values(self, statistics, last_trip,last_charge):
        self._value = last_trip.get("duration_seconds") if last_trip else None

class FordTriplogLastDurationFormattedSensor(FordTriplogSensorBase):
    """Formatted duration of the last trip."""

    _attr_translation_key = "last_driving_time"
    _attr_unique_id = "ford_triplog_last_trip_duration_formatted"
    _attr_icon = "mdi:clock-time-eight-outline"

    def update_values(self, statistics, last_trip,last_charge):
        self._value = format_duration(
            last_trip.get("duration_seconds")
            if last_trip
            else None
        )

class FordTriplogLastStartAddressSensor(FordTriplogSensorBase):
    _attr_translation_key = "last_start_address"
    _attr_unique_id = "ford_triplog_last_trip_start_address"
    _attr_icon = ICON_START

    def update_values(self, statistics, last_trip,last_charge):
        self._value = format_address_short(
            last_trip.get("start_address")
            if last_trip
            else None
        )

class FordTriplogLastEndAddressSensor(FordTriplogSensorBase):
    _attr_translation_key = "last_destination"
    _attr_unique_id = "ford_triplog_last_trip_end_address"
    _attr_icon = ICON_DESTINATION

    def update_values(self, statistics, last_trip,last_charge):
        self._value = format_address_short(
            last_trip.get("end_address")
            if last_trip
            else None
        )

class FordTriplogLastStartTimeSensor(FordTriplogSensorBase):
    """Formatted start time of the last trip."""

    _attr_translation_key = "last_start_time"
    _attr_unique_id = "ford_triplog_last_trip_start_time"
    _attr_icon = ICON_START_TIME

    def update_values(self, statistics, last_trip,last_charge):
        self._value = format_datetime(
            last_trip.get("start_time")
            if last_trip
            else None,
            self.translations["today"],
            self.translations["yesterday"],
        )


class FordTriplogLastEndTimeSensor(FordTriplogSensorBase):
    """Formatted end time of the last trip."""

    _attr_translation_key = "last_end_time"
    _attr_unique_id = "ford_triplog_last_trip_end_time"
    _attr_icon = ICON_END_TIME

    def update_values(self, statistics, last_trip,last_charge):
        self._value = format_datetime(
            last_trip.get("end_time")
            if last_trip
            else None,
            self.translations["today"],
            self.translations["yesterday"],
        )
        
class FordTriplogLastChargeSensor(FordTriplogSensorBase):
    """Compact summary of the last completed charging session."""

    # The reduced charging curve is for dashboards only; the full curve is
    # kept in the Triplog database, so the recorder does not store it.
    _unrecorded_attributes = frozenset({"power_curve"})
    _attr_translation_key = "last_charge"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_unique_id = "ford_triplog_last_charge"
    _attr_icon = "mdi:ev-station"

    def __init__(self, coordinator, history, translations) -> None:
        super().__init__(coordinator, history, translations)
        self._attributes: dict[str, Any] = {}
        self._power_curve_charge_id: str | None = None
        self._power_curve: list[list[Any]] | None = None
        self._power_summary: dict[str, Any] = {}

    async def async_update(self) -> None:
        await super().async_update()
        await self._async_update_power_curve()

    async def _async_update_power_curve(self) -> None:
        """Attach a reduced charging curve (max. 100 points) if recorded."""

        charge_id = self._attributes.get("charge_id")
        if not charge_id:
            self._power_curve_charge_id = None
            self._power_curve = None
            self._power_summary = {}
            return
        # The coordinator proxy follows the selected vehicle.
        database = getattr(
            getattr(self.coordinator, "storage", None), "database", None
        )
        cache_key = f"{getattr(database, 'vehicle_id', None)}:{charge_id}"
        if cache_key != self._power_curve_charge_id:
            curve = (
                await database.load_charge_power_curve(charge_id)
                if database is not None
                else None
            )
            self._power_curve_charge_id = cache_key
            self._power_curve = (
                downsample_charge_power((curve or {}).get("samples") or [])
                or None
            )
            self._power_summary = {
                key: (curve or {}).get(key)
                for key in (
                    "power_peak_kw",
                    "power_average_kw",
                    "power_energy_kwh",
                    "power_sample_count",
                )
                if (curve or {}).get(key) is not None
            }
        self._attributes.update(self._power_summary)
        if self._power_curve:
            self._attributes["power_curve"] = self._power_curve

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime | None:
        """Parse a stored ISO timestamp for a timestamp sensor."""

        if not value:
            return None

        try:
            timestamp = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None

        if timestamp.tzinfo is None:
            return timestamp.astimezone()

        return timestamp

    @staticmethod
    def _distance_m(
        latitude_1: float,
        longitude_1: float,
        latitude_2: float,
        longitude_2: float,
    ) -> float:
        """Calculate distance between two coordinates in metres."""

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

    def _resolve_zone_name(
        self,
        latitude: Any,
        longitude: Any,
    ) -> str | None:
        """Return the closest matching Home Assistant zone."""

        try:
            charge_latitude = float(latitude)
            charge_longitude = float(longitude)
        except (TypeError, ValueError):
            return None

        matching_zone: tuple[float, str] | None = None

        for zone_state in self.hass.states.async_all("zone"):
            zone_latitude = zone_state.attributes.get("latitude")
            zone_longitude = zone_state.attributes.get("longitude")
            zone_radius = zone_state.attributes.get("radius", 100)

            try:
                distance = self._distance_m(
                    charge_latitude,
                    charge_longitude,
                    float(zone_latitude),
                    float(zone_longitude),
                )
                radius = max(0.0, float(zone_radius))
            except (TypeError, ValueError):
                continue

            if distance > radius:
                continue

            zone_name = str(
                zone_state.attributes.get(
                    "friendly_name",
                    zone_state.name,
                )
            ).strip()

            if not zone_name:
                continue

            if matching_zone is None or distance < matching_zone[0]:
                matching_zone = (distance, zone_name)

        return matching_zone[1] if matching_zone else None

    @staticmethod
    def _duration_seconds(last_charge: dict[str, Any]) -> int | None:
        """Return actual energy-transfer time (exclude plugged-in idle time)."""
        return charging_duration_seconds(last_charge)

    @staticmethod
    def _soc_added(last_charge: dict[str, Any]) -> float | None:
        """Return stored or calculated SOC increase."""

        value = last_charge.get("soc_added")
        if value is not None:
            try:
                return round(float(value), 1)
            except (TypeError, ValueError):
                pass

        start_soc = last_charge.get("start_soc")
        end_soc = last_charge.get("end_soc")

        try:
            return round(float(end_soc) - float(start_soc), 1)
        except (TypeError, ValueError):
            return None

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        if not last_charge:
            self._value = None
            self._attributes = {}
            return

        self._value = self._parse_timestamp(
            charging_end_time(last_charge)
            or last_charge.get("start_time")
        )

        duration_seconds = self._duration_seconds(last_charge)
        soc_added = self._soc_added(last_charge)

        address = format_address_short(last_charge.get("start_address"))
        latitude = last_charge.get("start_latitude")
        longitude = last_charge.get("start_longitude")
        zone_name = self._resolve_zone_name(latitude, longitude)

        charging_location = (
            last_charge.get("charging_site_name")
            or last_charge.get("charging_site_brand")
            or last_charge.get("charging_site_operator")
            or last_charge.get("charging_site_network")
            or address
        )

        display_location = (
            last_charge.get("manual_location")
            or zone_name
            or charging_location
            or address
            or self.translations["unknown"]
        )

        attributes = {
            "start_time": last_charge.get("start_time"),
            "end_time": charging_end_time(last_charge),
            "plug_out_time": last_charge.get("end_time"),
            "plug_duration_seconds": plug_duration_seconds(last_charge),
            "detected_start_time": last_charge.get("detected_start_time"),
            "detected_end_time": last_charge.get("detected_end_time"),
            "duration_seconds": duration_seconds,
            "duration": (
                format_duration(duration_seconds)
                if duration_seconds is not None
                else None
            ),
            "start_soc": last_charge.get("start_soc"),
            "end_soc": last_charge.get("end_soc"),
            "initial_start_soc": last_charge.get("initial_start_soc"),
            "stabilized_start_soc": last_charge.get("stabilized_start_soc"),
            "stabilized_start_soc_time": last_charge.get(
                "stabilized_start_soc_time"
            ),
            "start_soc_source": last_charge.get("start_soc_source"),
            "completion_soc": last_charge.get("completion_soc"),
            "completion_time": last_charge.get("completion_time"),
            "end_soc_source": last_charge.get("end_soc_source"),
            "fordpass_start_soc": last_charge.get("fordpass_start_soc"),
            "fordpass_end_soc": last_charge.get("fordpass_end_soc"),
            "charging_type": last_charge.get("charging_type"),
            "charger_energy_output_kwh": last_charge.get(
                "charger_energy_output_kwh"
            ),
            "last_live_charging_soc": last_charge.get(
                "last_live_charging_soc"
            ),
            "last_live_charging_status": last_charge.get(
                "last_live_charging_status"
            ),
            "last_live_charging_updated_at": last_charge.get(
                "last_live_charging_updated_at"
            ),
            "soc_added": soc_added,
            "energy_added_kwh": last_charge.get("energy_added_kwh"),
            "energy_added_kwh_fordpass": last_charge.get(
                "energy_added_kwh_fordpass"
            ),
            "energy_added_kwh_charging_status": last_charge.get(
                "energy_added_kwh_charging_status"
            ),
            "energy_added_kwh_calculated": last_charge.get(
                "energy_added_kwh_calculated"
            ),
            "energy_source": last_charge.get("energy_source"),
            "energy_billed_kwh": last_charge.get(
                "energy_billed_kwh"
            ),
            "energy_billed_source": last_charge.get(
                "energy_billed_source"
            ),
            "charging_loss_kwh": last_charge.get(
                "charging_loss_kwh"
            ),
            "charging_loss_percent": last_charge.get(
                "charging_loss_percent"
            ),
            "energy_cost": last_charge.get("energy_cost"),
            "session_fee": last_charge.get("session_fee"),
            "time_fee": last_charge.get("time_fee"),
            "blocking_fee": last_charge.get("blocking_fee"),
            "parking_fee": last_charge.get("parking_fee"),
            "other_cost": last_charge.get("other_cost"),
            "cost_total": last_charge.get("cost_total"),
            "currency": last_charge.get("currency"),
            "energy_price_per_kwh": last_charge.get(
                "energy_price_per_kwh"
            ),
            "effective_price_per_kwh": last_charge.get(
                "effective_price_per_kwh"
            ),
            "cost_source": last_charge.get("cost_source"),
            "cost_verified": last_charge.get("cost_verified"),
            **dynamic_price_diagnostics(last_charge),
            "receipt_filename": last_charge.get(
                "receipt_filename"
            ),
            "auto_memo": last_charge.get("auto_memo"),
            "display_location": display_location,
            "zone_name": zone_name,
            "charging_location": charging_location,
            "address": address,
            "latitude": latitude,
            "longitude": longitude,
            "charging_site_id": last_charge.get("charging_site_id"),
            "charging_site_name": last_charge.get("charging_site_name"),
            "charging_site_brand": last_charge.get("charging_site_brand"),
            "charging_site_operator": last_charge.get(
                "charging_site_operator"
            ),
            "charging_site_network": last_charge.get(
                "charging_site_network"
            ),
            "charging_site_power_kw": last_charge.get(
                "charging_site_power_kw"
            ),
            "charging_site_connectors": last_charge.get(
                "charging_site_connectors"
            ),
            "charging_site_quality": last_charge.get(
                "charging_site_quality"
            ),
            "charging_site_distance_m": last_charge.get(
                "charging_site_distance_m"
            ),
            "trip_id": last_charge.get("trip_id"),
            "journey_id": last_charge.get("journey_id"),
            "charge_id": last_charge.get("charge_id"),
        }

        self._attributes = {
            key: value
            for key, value in attributes.items()
            if value is not None
        }

    @property
    def extra_state_attributes(self):
        return self._attributes


class FordTriplogLastChargeStartTimeSensor(FordTriplogSensorBase):
    """Formatted start time of the last charging session."""

    _attr_translation_key = "last_charge_start_time"
    _attr_unique_id = "ford_triplog_last_charge_start_time"
    _attr_icon = "mdi:ev-station"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = format_datetime(
            last_charge.get("start_time")
            if last_charge
            else None,
            self.translations["today"],
            self.translations["yesterday"],
        )

class FordTriplogLastChargeEndTimeSensor(FordTriplogSensorBase):
    """Formatted end time of the last charging session."""

    _attr_translation_key = "last_charge_end_time"
    _attr_unique_id = "ford_triplog_last_charge_end_time"
    _attr_icon = "mdi:ev-station"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = format_datetime(
            charging_end_time(last_charge)
            if last_charge
            else None,
            self.translations["today"],
            self.translations["yesterday"],
        )        
class FordTriplogLastChargeStartSocSensor(FordTriplogSensorBase):
    """SOC at the start of the last charging session."""

    _attr_translation_key = "last_charge_start_soc"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_unique_id = "ford_triplog_last_charge_start_soc"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = ICON_SOC

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            last_charge.get("start_soc")
            if last_charge
            else None
        )
class FordTriplogLastChargeEndSocSensor(FordTriplogSensorBase):
    """SOC at the end of the last charging session."""

    _attr_translation_key = "last_charge_end_soc"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_unique_id = "ford_triplog_last_charge_end_soc"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = ICON_SOC

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            last_charge.get("end_soc")
            if last_charge
            else None
        )

class FordTriplogLastChargeSocAddedSensor(FordTriplogSensorBase):
    """SOC added during the last charging session."""

    _attr_translation_key = "last_charge_soc_added"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_unique_id = "ford_triplog_last_charge_soc_added"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:battery-plus"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        if not last_charge:
            self._value = None
            return

        start = last_charge.get("start_soc")
        end = last_charge.get("end_soc")

        if start is None or end is None:
            self._value = None
            return

        self._value = round(end - start, 1)        

class FordTriplogLastChargeDurationSensor(FordTriplogSensorBase):
    """Duration of the last charging session."""

    _attr_translation_key = "last_charge_duration"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_unique_id = "ford_triplog_last_charge_duration"
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:clock-outline"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        if not last_charge:
            self._value = None
            return

        self._value = charging_duration_seconds(last_charge)

class FordTriplogLastChargeEnergySensor(FordTriplogSensorBase):
    """Primary energy value of the last charging session."""

    _attr_translation_key = "last_charge_energy"
    _attr_unique_id = "ford_triplog_last_charge_energy"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:lightning-bolt"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            last_charge.get("energy_added_kwh")
            if last_charge
            else None
        )


class FordTriplogLastChargeEnergyFordPassSensor(FordTriplogSensorBase):
    """Ford Last Charge vehicle-energy value."""

    _attr_translation_key = "last_charge_energy_fordpass"
    _attr_unique_id = "ford_triplog_last_charge_energy_fordpass"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:car-electric"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            last_charge.get("energy_added_kwh_fordpass")
            if last_charge
            else None
        )


class FordTriplogLastChargeEnergyCalculatedSensor(
    FordTriplogSensorBase
):
    """Calculated energy value of the last charging session."""

    _attr_translation_key = "last_charge_energy_calculated"
    _attr_unique_id = "ford_triplog_last_charge_energy_calculated"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:calculator"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            last_charge.get("energy_added_kwh_calculated")
            if last_charge
            else None
        )


class FordTriplogLastChargeEnergySourceSensor(
    FordTriplogSensorBase
):
    """Source used for the primary charging energy value."""

    _attr_translation_key = "last_charge_energy_source"
    _attr_unique_id = "ford_triplog_last_charge_energy_source"
    _attr_icon = "mdi:source-branch"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            last_charge.get("energy_source")
            if last_charge
            else None
        )


class FordTriplogLastChargeStartAddressSensor(FordTriplogSensorBase):
    """Address of the last charging session."""

    _attr_translation_key = "last_charging_location"
    _attr_unique_id = "ford_triplog_last_charge_address"
    _attr_icon = "mdi:map-marker"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        if not last_charge:
            self._value = None
            return

        address = last_charge.get("start_address")

        if isinstance(address, dict):
            self._value = address.get("display_name")

            if not self._value:
                road = address.get("road", "")
                house = address.get("house_number", "")
                postcode = address.get("postcode", "")
                city = address.get("city", "")

                street = f"{road} {house}".strip()
                locality = f"{postcode} {city}".strip()

                self._value = (
                    f"{street}, {locality}".strip(", ")
                    if street or locality
                    else self.translations["no_gps_data"]
                )
        else:
            self._value = address or self.translations["no_gps_data"]
    
class FordTriplogLastChargingSiteSensor(FordTriplogSensorBase):
    """Resolved charging location of the last charging session."""

    _attr_translation_key = "last_charging_site"
    _attr_unique_id = "ford_triplog_last_charging_site"
    _attr_icon = "mdi:ev-station"

    def __init__(self, coordinator, history, translations) -> None:
        super().__init__(coordinator, history, translations)
        self._attributes: dict[str, Any] = {}

    @staticmethod
    def _distance_m(
        latitude_1: float,
        longitude_1: float,
        latitude_2: float,
        longitude_2: float,
    ) -> float:
        """Calculate distance between two coordinates in metres."""

        earth_radius_m = 6_371_000

        lat_1 = math.radians(latitude_1)
        lat_2 = math.radians(latitude_2)
        delta_lat = math.radians(latitude_2 - latitude_1)
        delta_lon = math.radians(longitude_2 - longitude_1)

        a = (
            math.sin(delta_lat / 2) ** 2
            + math.cos(lat_1)
            * math.cos(lat_2)
            * math.sin(delta_lon / 2) ** 2
        )

        return earth_radius_m * 2 * math.atan2(
            math.sqrt(a),
            math.sqrt(1 - a),
        )

    def _resolve_zone_name(
        self,
        latitude: Any,
        longitude: Any,
    ) -> str | None:
        """Resolve coordinates against configured Home Assistant zones."""

        try:
            charge_latitude = float(latitude)
            charge_longitude = float(longitude)
        except (TypeError, ValueError):
            return None

        matching_zone: tuple[float, str] | None = None

        for zone_state in self.hass.states.async_all("zone"):
            zone_latitude = zone_state.attributes.get("latitude")
            zone_longitude = zone_state.attributes.get("longitude")
            zone_radius = zone_state.attributes.get("radius", 100)

            try:
                distance = self._distance_m(
                    charge_latitude,
                    charge_longitude,
                    float(zone_latitude),
                    float(zone_longitude),
                )
                radius = float(zone_radius)
            except (TypeError, ValueError):
                continue

            if distance > radius:
                continue

            zone_name = zone_state.attributes.get(
                "friendly_name",
                zone_state.name,
            )

            if (
                matching_zone is None
                or distance < matching_zone[0]
            ):
                matching_zone = (distance, zone_name)

        return matching_zone[1] if matching_zone else None

    @staticmethod
    def _fordpass_location(
        last_charge: dict[str, Any],
    ) -> dict[str, Any]:
        """Return the FordPass location dictionary when available."""

        snapshot = last_charge.get("fordpass_last_charge")

        if not isinstance(snapshot, dict):
            return {}

        attributes = snapshot.get("attributes")

        if not isinstance(attributes, dict):
            return {}

        location = attributes.get("location")
        return location if isinstance(location, dict) else {}

    @staticmethod
    def _address_fallback(
        last_charge: dict[str, Any],
        fordpass_location: dict[str, Any],
    ) -> str | None:
        """Build a readable address fallback."""

        fordpass_address = fordpass_location.get("address")

        if isinstance(fordpass_address, dict):
            address_1 = fordpass_address.get("address1")
            postcode = fordpass_address.get("postalCode")
            city = fordpass_address.get("city")

            locality = " ".join(
                part for part in (postcode, city) if part
            )

            if address_1 and locality:
                return f"{address_1}, {locality}"
            if address_1:
                return address_1
            if locality:
                return locality

        start_address = last_charge.get("start_address")

        if isinstance(start_address, dict):
            road = start_address.get("road")
            house_number = start_address.get("house_number")
            postcode = start_address.get("postcode")
            city = start_address.get("city")

            street = " ".join(
                str(part)
                for part in (road, house_number)
                if part
            )
            locality = " ".join(
                str(part)
                for part in (postcode, city)
                if part
            )

            if street and locality:
                return f"{street}, {locality}"
            return street or locality or start_address.get("display")

        return start_address if isinstance(start_address, str) else None

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        if not last_charge:
            self._value = None
            self._attributes = {}
            return

        fordpass_location = self._fordpass_location(last_charge)

        latitude = (
            fordpass_location.get("latitude")
            or last_charge.get("start_latitude")
        )
        longitude = (
            fordpass_location.get("longitude")
            or last_charge.get("start_longitude")
        )

        zone_name = self._resolve_zone_name(latitude, longitude)
        fordpass_name = fordpass_location.get("name")

        site_name = last_charge.get("charging_site_name")
        brand = last_charge.get("charging_site_brand")
        operator = last_charge.get("charging_site_operator")
        network = (
            last_charge.get("charging_site_network")
            or fordpass_location.get("network")
        )
        address = self._address_fallback(
            last_charge,
            fordpass_location,
        )

        stored_location = last_charge.get("start_address")
        stored_display_name = (
            stored_location.get("display_name")
            if isinstance(stored_location, dict)
            else None
        )

        self._value = (
            stored_display_name
            or zone_name
            or fordpass_name
            or site_name
            or brand
            or operator
            or network
            or address
            or self.translations["no_gps_data"]
        )

        self._attributes = {
            "resolved_from": (
                stored_location.get("source")
                if isinstance(stored_location, dict)
                and stored_location.get("source")
                else "zone"
                if zone_name
                else "fordpass_name"
                if fordpass_name
                else "osm"
                if any((site_name, brand, operator))
                else "fordpass_network"
                if network and network != "UNKNOWN"
                else "address"
                if address
                else None
            ),
            "zone": zone_name,
            "fordpass_name": fordpass_name,
            "address": address,
            "latitude": latitude,
            "longitude": longitude,
            "site_id": last_charge.get("charging_site_id"),
            "name": site_name,
            "brand": brand,
            "operator": operator,
            "network": network,
            "power_kw": last_charge.get("charging_site_power_kw", []),
            "capacity": last_charge.get("charging_site_capacity", []),
            "connectors": last_charge.get(
                "charging_site_connectors",
                [],
            ),
            "quality": last_charge.get("charging_site_quality"),
            "distance_m": last_charge.get(
                "charging_site_distance_m"
            ),
        }

    @property
    def extra_state_attributes(self):
        return self._attributes


class FordTriplogLastTripStartSocSensor(FordTriplogSensorBase):
    """SOC at the start of the last trip."""

    _attr_translation_key = "last_trip_start_soc"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_unique_id = "ford_triplog_last_trip_start_soc"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = ICON_SOC

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            last_trip.get("start_soc")
            if last_trip
            else None
        )
class FordTriplogLastTripEndSocSensor(FordTriplogSensorBase):
    """SOC at the end of the last trip."""

    _attr_translation_key = "last_trip_end_soc"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_unique_id = "ford_triplog_last_trip_end_soc"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = ICON_SOC

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            last_trip.get("end_soc")
            if last_trip
            else None
        )

class FordTriplogLastTripSocUsedSensor(FordTriplogSensorBase):
    """SOC used during the last trip."""

    _attr_translation_key = "last_trip_soc_used"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_unique_id = "ford_triplog_last_trip_soc_used"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:battery-minus"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        if not last_trip:
            self._value = None
            return

        start = last_trip.get("start_soc")
        end = last_trip.get("end_soc")

        if start is None or end is None:
            self._value = None
            return

        self._value = round(start - end, 1)

class FordTriplogLastTripSocRecoveredSensor(FordTriplogSensorBase):
    """Net SOC recovered during the last trip."""

    _attr_translation_key = "last_trip_soc_recovered"
    _attr_unique_id = "ford_triplog_last_trip_soc_recovered"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:battery-plus"

    def update_values(self, statistics, last_trip, last_charge):
        if not last_trip:
            self._value = None
            return

        start = last_trip.get("start_soc")
        end = last_trip.get("end_soc")
        if start is None or end is None:
            self._value = None
            return

        try:
            self._value = round(max(float(end) - float(start), 0.0), 1)
        except (TypeError, ValueError):
            self._value = None


class FordTriplogLastTripRegeneratedEnergySensor(FordTriplogSensorBase):
    """SOC-derived net recuperation energy during the last trip."""

    _attr_translation_key = "last_trip_regenerated_energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_unique_id = "ford_triplog_last_trip_regenerated_energy"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:battery-sync-outline"

    def update_values(self, statistics, last_trip, last_charge):
        if not last_trip:
            self._value = None
            return

        stored = last_trip.get("regenerated_energy_kwh")
        if stored is not None:
            try:
                self._value = round(max(float(stored), 0.0), 2)
                return
            except (TypeError, ValueError):
                pass

        start = last_trip.get("start_soc")
        end = last_trip.get("end_soc")
        if start is None or end is None:
            self._value = None
            return

        try:
            recovered = max(float(end) - float(start), 0.0)
            capacity = float(
                last_trip.get("battery_capacity_kwh")
                or self.coordinator.battery_capacity
            )
            self._value = round(recovered * capacity / 100.0, 2)
        except (TypeError, ValueError):
            self._value = None


class FordTriplogRecuperationStatisticsSensor(FordTriplogSensorBase):
    """Aggregate SOC-based net recuperation statistics."""

    _attr_translation_key = "recuperation_statistics"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_unique_id = "ford_triplog_recuperation_statistics"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:battery-sync"

    def __init__(self, coordinator, history, translations) -> None:
        super().__init__(coordinator, history, translations)
        self._attributes: dict[str, Any] = {}

    def update_values(self, statistics, last_trip, last_charge):
        statistics = statistics or {}
        self._value = statistics.get("total_regenerated_energy_kwh", 0.0)
        top = statistics.get("top_regen_trip")
        self._attributes = {
            "total_soc_recovered": statistics.get("total_soc_recovered", 0.0),
            "regen_trip_count": statistics.get("regen_trip_count", 0),
            "average_regenerated_energy_kwh": statistics.get(
                "average_regenerated_energy_kwh", 0.0
            ),
            "top_regen_trip": top,
            "calculation": "soc_net_gain",
        }

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._attributes


class FordTriplogChargingMonthlyStatisticsSensor(FordTriplogSensorBase):
    """Current-month charging energy and costs by Home, Work and External."""

    _attr_translation_key = "charging_monthly_statistics"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_unique_id = "ford_triplog_charging_monthly_statistics"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:calendar-month"

    def __init__(self, coordinator, history, translations) -> None:
        super().__init__(coordinator, history, translations)
        self._attributes: dict[str, Any] = {}

    @staticmethod
    def _optional_float(value: Any) -> float | None:
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @classmethod
    def _energy_for_charge(cls, charge: dict[str, Any]) -> tuple[float, str]:
        priorities = (
            ("energy_billed_kwh", "billed"),
            ("energy_added_kwh", "vehicle"),
            ("energy_added_kwh_charging_status", "charging_status"),
            ("energy_added_kwh_fordpass", "ford_last_charge"),
            ("energy_added_kwh_calculated", "soc_calculated"),
        )
        for key, source in priorities:
            value = cls._optional_float(charge.get(key))
            if value is not None and value >= 0:
                return value, source
        return 0.0, "none"

    @staticmethod
    def _distance_meters(
        latitude_1: float,
        longitude_1: float,
        latitude_2: float,
        longitude_2: float,
    ) -> float:
        earth_radius_m = 6_371_000.0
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
            math.sqrt(value), math.sqrt(1 - value)
        )

    @classmethod
    def _site_type_for_charge(
        cls,
        charge: dict[str, Any],
        sites: list[dict[str, Any]],
    ) -> str:
        cost_source = str(charge.get("cost_source") or "").strip().lower()
        if cost_source == "home_tariff":
            return "home"

        explicit_type = str(
            charge.get("charging_site_type") or ""
        ).strip().lower()
        if explicit_type in {"home", "work"}:
            return explicit_type

        charge_site_id = str(charge.get("charging_site_id") or "").strip()
        if charge_site_id:
            for site in sites:
                if str(site.get("site_id") or "").strip() == charge_site_id:
                    site_type = str(site.get("type") or "public").strip().lower()
                    if site_type in {"home", "work"}:
                        return site_type

        latitude = charge.get("end_latitude")
        longitude = charge.get("end_longitude")
        if latitude is None or longitude is None:
            latitude = charge.get("start_latitude")
            longitude = charge.get("start_longitude")

        try:
            charge_lat = float(latitude)
            charge_lon = float(longitude)
        except (TypeError, ValueError):
            return "external"

        best_type = "external"
        best_distance: float | None = None
        for site in sites:
            site_type = str(site.get("type") or "public").strip().lower()
            if site_type not in {"home", "work"}:
                continue
            try:
                distance = cls._distance_meters(
                    charge_lat,
                    charge_lon,
                    float(site["latitude"]),
                    float(site["longitude"]),
                )
                radius = float(site.get("radius") or 0.0)
            except (KeyError, TypeError, ValueError):
                continue
            if radius <= 0 or distance > radius:
                continue
            if best_distance is None or distance < best_distance:
                best_distance = distance
                best_type = site_type

        return best_type

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CHARGE_DATA_UPDATED,
                self._handle_charge_data_updated,
            )
        )

    def _handle_charge_data_updated(self, *_args: Any) -> None:
        self.hass.add_job(self._async_refresh_from_charge_update)

    async def _async_refresh_from_charge_update(self) -> None:
        await self.async_update()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        charges = await self.history.get_all_charges()
        try:
            sites = await self.coordinator.user_charging_site_storage.async_load()
        except (OSError, ValueError):
            sites = []

        now = dt_util.now()
        current_month_key = now.strftime("%Y-%m")
        work_defined = any(
            str(site.get("type") or "").strip().lower() == "work"
            for site in sites
        )

        def empty_period() -> dict[str, dict[str, float | int]]:
            return {
                "home": {"energy": 0.0, "cost": 0.0, "count": 0},
                "work": {"energy": 0.0, "cost": 0.0, "count": 0},
                "external": {"energy": 0.0, "cost": 0.0, "count": 0},
            }

        def month_key_offset(offset: int) -> str:
            month_index = now.year * 12 + (now.month - 1) + offset
            year, month_zero = divmod(month_index, 12)
            return f"{year:04d}-{month_zero + 1:02d}"

        # Keep a stable rolling window including the current month.
        month_keys = [month_key_offset(offset) for offset in range(-11, 1)]
        monthly_periods = {key: empty_period() for key in month_keys}

        # Older history remains compact: only the two preceding calendar years.
        yearly_keys = [str(now.year - 1), str(now.year - 2)]
        yearly_periods = {key: empty_period() for key in yearly_keys}

        currencies: set[str] = set()
        energy_sources: dict[str, int] = {}

        def add_to_period(
            period: dict[str, dict[str, float | int]],
            category: str,
            energy: float,
            cost: float,
        ) -> None:
            row = period[category]
            row["energy"] = float(row["energy"]) + energy
            row["cost"] = float(row["cost"]) + cost
            row["count"] = int(row["count"]) + 1

        for charge in charges:
            if not charge.get("include_in_statistics", True):
                continue
            start_time = charge.get("start_time")
            if not start_time:
                continue
            try:
                parsed = datetime.fromisoformat(
                    str(start_time).replace("Z", "+00:00")
                )
                local_start = dt_util.as_local(parsed)
            except (TypeError, ValueError):
                continue

            charge_month_key = local_start.strftime("%Y-%m")
            charge_year_key = local_start.strftime("%Y")
            if (
                charge_month_key not in monthly_periods
                and charge_year_key not in yearly_periods
            ):
                continue

            category = self._site_type_for_charge(charge, sites)
            energy, energy_source = self._energy_for_charge(charge)
            cost = self._optional_float(charge.get("cost_total")) or 0.0

            if charge_month_key in monthly_periods:
                add_to_period(
                    monthly_periods[charge_month_key], category, energy, cost
                )

            if charge_year_key in yearly_periods:
                add_to_period(
                    yearly_periods[charge_year_key], category, energy, cost
                )

            if charge_month_key == current_month_key:
                currency = str(charge.get("currency") or "").strip().upper()
                if currency:
                    currencies.add(currency)
                energy_sources[energy_source] = (
                    energy_sources.get(energy_source, 0) + 1
                )

        def serialize_period(
            period: dict[str, dict[str, float | int]]
        ) -> dict[str, Any]:
            home = period["home"]
            work = period["work"]
            external = period["external"]
            total_energy = (
                float(home["energy"])
                + float(work["energy"])
                + float(external["energy"])
            )
            total_cost = (
                float(home["cost"])
                + float(work["cost"])
                + float(external["cost"])
            )
            total_count = (
                int(home["count"])
                + int(work["count"])
                + int(external["count"])
            )
            result: dict[str, Any] = {
                "home_energy_kwh": round(float(home["energy"]), 2),
                "home_cost": round(float(home["cost"]), 2),
                "home_charge_count": int(home["count"]),
                "external_energy_kwh": round(float(external["energy"]), 2),
                "external_cost": round(float(external["cost"]), 2),
                "external_charge_count": int(external["count"]),
                "total_energy_kwh": round(total_energy, 2),
                "total_cost": round(total_cost, 2),
                "total_charge_count": total_count,
            }
            if work_defined or int(work["count"]) > 0:
                result.update({
                    "work_energy_kwh": round(float(work["energy"]), 2),
                    "work_cost": round(float(work["cost"]), 2),
                    "work_charge_count": int(work["count"]),
                })
            return result

        monthly_breakdown = {
            key: serialize_period(monthly_periods[key]) for key in month_keys
        }
        yearly_summary = {
            key: serialize_period(yearly_periods[key]) for key in yearly_keys
        }

        current = monthly_breakdown[current_month_key]
        self._value = current["total_energy_kwh"]
        self._attributes = {
            "month": current_month_key,
            "home_energy_month_kwh": current["home_energy_kwh"],
            "home_cost_month": current["home_cost"],
            "home_charge_count_month": current["home_charge_count"],
            "external_energy_month_kwh": current["external_energy_kwh"],
            "external_cost_month": current["external_cost"],
            "external_charge_count_month": current["external_charge_count"],
            "total_energy_month_kwh": current["total_energy_kwh"],
            "total_cost_month": current["total_cost"],
            "total_charge_count_month": current["total_charge_count"],
            "currency": next(iter(currencies)) if len(currencies) == 1 else None,
            "currencies": sorted(currencies) if len(currencies) > 1 else None,
            "energy_source_counts": energy_sources,
            "energy_priority": "billed > vehicle > charging_status > ford_last_charge > soc_calculated",
            "monthly_breakdown": monthly_breakdown,
            "yearly_summary": yearly_summary,
        }
        if "work_energy_kwh" in current:
            self._attributes.update({
                "work_energy_month_kwh": current["work_energy_kwh"],
                "work_cost_month": current["work_cost"],
                "work_charge_count_month": current["work_charge_count"],
            })
        self._attributes = {
            key: value for key, value in self._attributes.items()
            if value is not None
        }

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._attributes


class FordTriplogEnergyHistorySensor(SensorEntity):
    """Expose a read-only 12-month charging summary for all loaded vehicles.

    The sensor is deliberately independent from ``select.ford_triplog_fahrzeug``.
    It reads every loaded vehicle runtime directly and is intended as a compact
    machine-readable interface for consumers such as a separate Energy History
    integration.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_name = "Energy History"
    _attr_unique_id = "ford_triplog_energy_history"
    _attr_icon = "mdi:database-clock"
    _unrecorded_attributes = frozenset({"vehicles"})

    _WINDOW_MONTHS = 12
    _SCHEMA_VERSION = 1
    _ENERGY_PRIORITY = (
        "billed > vehicle > charging_status > ford_last_charge > soc_calculated"
    )

    def __init__(self) -> None:
        self._attr_native_value = 0
        self._attributes: dict[str, Any] = {}

    async def async_added_to_hass(self) -> None:
        """Refresh when charging data or the loaded vehicle set changes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CHARGE_DATA_UPDATED,
                self._handle_source_update,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_VEHICLE_LIST_UPDATED,
                self._handle_source_update,
            )
        )
        await self._async_refresh()

    @callback
    def _handle_source_update(self, *_args: Any) -> None:
        """Schedule a refresh without changing the shared vehicle selector."""
        self.hass.add_job(self._async_refresh_and_write)

    async def _async_refresh_and_write(self) -> None:
        """Refresh data and publish the entity state."""
        await self._async_refresh()
        self.async_write_ha_state()

    @staticmethod
    def _month_key_offset(now: datetime, offset: int) -> str:
        """Return a YYYY-MM key relative to *now*."""
        month_index = now.year * 12 + (now.month - 1) + offset
        year, month_zero = divmod(month_index, 12)
        return f"{year:04d}-{month_zero + 1:02d}"

    @staticmethod
    def _empty_period() -> dict[str, dict[str, float | int]]:
        """Return one empty monthly aggregation bucket."""
        return {
            "home": {"energy": 0.0, "cost": 0.0, "count": 0},
            "work": {"energy": 0.0, "cost": 0.0, "count": 0},
            "external": {"energy": 0.0, "cost": 0.0, "count": 0},
        }

    @staticmethod
    def _serialize_period(
        period: dict[str, dict[str, float | int]],
        currencies: set[str],
        energy_sources: dict[str, int],
    ) -> dict[str, Any]:
        """Convert an aggregation bucket into stable public attributes."""
        home = period["home"]
        work = period["work"]
        external = period["external"]

        total_energy = (
            float(home["energy"])
            + float(work["energy"])
            + float(external["energy"])
        )
        total_cost = (
            float(home["cost"])
            + float(work["cost"])
            + float(external["cost"])
        )
        total_count = (
            int(home["count"])
            + int(work["count"])
            + int(external["count"])
        )

        result: dict[str, Any] = {
            "home_energy_kwh": round(float(home["energy"]), 2),
            "home_cost": round(float(home["cost"]), 2),
            "home_charge_count": int(home["count"]),
            "work_energy_kwh": round(float(work["energy"]), 2),
            "work_cost": round(float(work["cost"]), 2),
            "work_charge_count": int(work["count"]),
            "external_energy_kwh": round(float(external["energy"]), 2),
            "external_cost": round(float(external["cost"]), 2),
            "external_charge_count": int(external["count"]),
            "total_energy_kwh": round(total_energy, 2),
            "total_cost": round(total_cost, 2),
            "total_charge_count": total_count,
            "energy_source_counts": dict(sorted(energy_sources.items())),
        }

        if len(currencies) == 1:
            result["currency"] = next(iter(currencies))
        elif len(currencies) > 1:
            result["currencies"] = sorted(currencies)

        return result

    async def _async_vehicle_summary(
        self,
        vehicle_id: int,
        runtime_data: dict[str, Any],
        month_keys: list[str],
    ) -> dict[str, Any] | None:
        """Build the 12-month charging summary for one loaded vehicle."""
        history = runtime_data.get("history")
        coordinator = runtime_data.get("coordinator")
        if history is None or coordinator is None:
            return None

        try:
            charges = await history.get_all_charges()
        except (OSError, ValueError):
            _LOGGER.exception(
                "Unable to load Energy History charging data for vehicle %s",
                vehicle_id,
            )
            return None

        try:
            sites = await coordinator.user_charging_site_storage.async_load()
        except (OSError, ValueError):
            sites = []

        monthly_periods = {key: self._empty_period() for key in month_keys}
        monthly_currencies: dict[str, set[str]] = {
            key: set() for key in month_keys
        }
        monthly_energy_sources: dict[str, dict[str, int]] = {
            key: {} for key in month_keys
        }

        for charge in charges:
            if not isinstance(charge, dict):
                continue
            if not charge.get("include_in_statistics", True):
                continue

            start_time = charge.get("start_time")
            if not start_time:
                continue

            try:
                parsed = datetime.fromisoformat(
                    str(start_time).replace("Z", "+00:00")
                )
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
                local_start = dt_util.as_local(parsed)
            except (TypeError, ValueError):
                continue

            month_key = local_start.strftime("%Y-%m")
            period = monthly_periods.get(month_key)
            if period is None:
                continue

            category = FordTriplogChargingMonthlyStatisticsSensor._site_type_for_charge(
                charge,
                sites,
            )
            energy, energy_source = (
                FordTriplogChargingMonthlyStatisticsSensor._energy_for_charge(charge)
            )
            cost = (
                FordTriplogChargingMonthlyStatisticsSensor._optional_float(
                    charge.get("cost_total")
                )
                or 0.0
            )

            row = period[category]
            row["energy"] = float(row["energy"]) + energy
            row["cost"] = float(row["cost"]) + cost
            row["count"] = int(row["count"]) + 1

            currency = str(charge.get("currency") or "").strip().upper()
            if currency:
                monthly_currencies[month_key].add(currency)

            sources = monthly_energy_sources[month_key]
            sources[energy_source] = sources.get(energy_source, 0) + 1

        monthly_breakdown = {
            key: self._serialize_period(
                monthly_periods[key],
                monthly_currencies[key],
                monthly_energy_sources[key],
            )
            for key in month_keys
        }

        vehicle = runtime_data.get("vehicle") or {}
        identity = runtime_data.get("vehicle_identity")
        vin = str(
            vehicle.get("vin")
            or getattr(identity, "vin", "")
            or ""
        ).strip()

        return {
            "vehicle_id": int(vehicle_id),
            "name": vehicle_display_name(self.hass, vehicle_id, runtime_data),
            "vin": vin or None,
            "monthly_breakdown": monthly_breakdown,
        }

    async def _async_refresh(self) -> None:
        """Load all vehicle summaries without touching the selector context."""
        now = dt_util.now()
        month_keys = [
            self._month_key_offset(now, offset)
            for offset in range(-(self._WINDOW_MONTHS - 1), 1)
        ]

        vehicles: list[dict[str, Any]] = []
        for vehicle_id, _entry_id, runtime_data in iter_vehicle_runtimes(self.hass):
            summary = await self._async_vehicle_summary(
                vehicle_id,
                runtime_data,
                month_keys,
            )
            if summary is not None:
                vehicles.append(summary)

        self._attr_native_value = len(vehicles)
        self._attributes = {
            "schema_version": self._SCHEMA_VERSION,
            "window_months": self._WINDOW_MONTHS,
            "window_start": month_keys[0],
            "window_end": month_keys[-1],
            "generated_at": now.isoformat(),
            "energy_priority": self._ENERGY_PRIORITY,
            "vehicles": vehicles,
        }

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._attributes

    @property
    def device_info(self) -> dict[str, Any]:
        return {
            "identifiers": {(DOMAIN, "ford_triplog")},
            "name": "Ford Triplog",
            "manufacturer": "Ford",
            "model": "Triplog",
            "sw_version": VERSION,
        }


class FordTriplogDrivingMonthlyStatisticsSensor(FordTriplogSensorBase):
    """Current-month driving statistics with rolling monthly/yearly summaries."""

    _attr_translation_key = "driving_monthly_statistics"
    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_unique_id = "ford_triplog_driving_monthly_statistics"
    _attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:car-clock"

    def __init__(self, coordinator, history, journey_storage, translations) -> None:
        super().__init__(coordinator, history, translations)
        self.journey_storage = journey_storage
        self._attributes: dict[str, Any] = {}

    @staticmethod
    def _optional_float(value: Any) -> float | None:
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _optional_int(value: Any) -> int:
        try:
            return int(value) if value is not None else 0
        except (TypeError, ValueError):
            return 0

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LAST_TRIP_UPDATED,
                self._handle_driving_data_updated,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LAST_JOURNEY_UPDATED,
                self._handle_driving_data_updated,
            )
        )

    def _handle_driving_data_updated(self, *_args: Any) -> None:
        self.hass.add_job(self._async_refresh_from_driving_update)

    async def _async_refresh_from_driving_update(self) -> None:
        await self.async_update()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        trips = await self.history.get_all_trips()
        journeys = (
            await self.journey_storage.get_all_journeys()
            if self.journey_storage is not None
            else []
        )

        now = dt_util.now()
        current_month_key = now.strftime("%Y-%m")

        def empty_period() -> dict[str, float | int]:
            return {
                "distance": 0.0,
                "trip_count": 0,
                "journey_count": 0,
                "duration_seconds": 0,
                "energy_used": 0.0,
                "soc_used": 0.0,
                "soc_recovered": 0.0,
                "regenerated_energy": 0.0,
                "regen_trip_count": 0,
            }

        def month_key_offset(offset: int) -> str:
            month_index = now.year * 12 + (now.month - 1) + offset
            year, month_zero = divmod(month_index, 12)
            return f"{year:04d}-{month_zero + 1:02d}"

        month_keys = [month_key_offset(offset) for offset in range(-11, 1)]
        monthly_periods = {key: empty_period() for key in month_keys}
        yearly_keys = [str(now.year - 1), str(now.year - 2)]
        yearly_periods = {key: empty_period() for key in yearly_keys}

        def parse_local_date(value: Any) -> datetime | None:
            if not value:
                return None
            try:
                parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                return dt_util.as_local(parsed)
            except (TypeError, ValueError):
                return None

        def add_trip(period: dict[str, float | int], trip: dict[str, Any]) -> None:
            distance = max(0.0, self._optional_float(trip.get("distance_km")) or 0.0)
            duration = max(0, self._optional_int(trip.get("duration_seconds")))
            energy = self._optional_float(trip.get("energy_used_kwh")) or 0.0
            soc_used = self._optional_float(trip.get("soc_used")) or 0.0

            # Older archived trips predate the dedicated recuperation fields.
            # Keep the monthly/yearly statistics consistent with the main
            # history statistics by reconstructing net SOC gain from the
            # trip start/end SOC when the stored recovery pair is unavailable.
            stored_soc_recovered = max(
                0.0,
                self._optional_float(trip.get("soc_recovered")) or 0.0,
            )
            stored_regenerated = max(
                0.0,
                self._optional_float(trip.get("regenerated_energy_kwh")) or 0.0,
            )

            if stored_soc_recovered > 0.0 and stored_regenerated > 0.0:
                soc_recovered = stored_soc_recovered
                regenerated = stored_regenerated
            elif distance > 0.0:
                start_soc = self._optional_float(trip.get("start_soc"))
                end_soc = self._optional_float(trip.get("end_soc"))
                if start_soc is not None and end_soc is not None:
                    soc_recovered = max(end_soc - start_soc, 0.0)
                    if soc_recovered > 0.0:
                        capacity = self._optional_float(
                            trip.get("battery_capacity_kwh")
                        )
                        if capacity is None or capacity <= 0.0:
                            capacity = self._optional_float(
                                self.coordinator.battery_capacity
                            ) or 0.0
                        regenerated = (
                            soc_recovered * capacity / 100.0
                            if capacity > 0.0
                            else 0.0
                        )
                    else:
                        soc_recovered = 0.0
                        regenerated = 0.0
                else:
                    soc_recovered = stored_soc_recovered
                    regenerated = stored_regenerated
            else:
                soc_recovered = stored_soc_recovered
                regenerated = stored_regenerated

            period["distance"] = float(period["distance"]) + distance
            period["trip_count"] = int(period["trip_count"]) + 1
            period["duration_seconds"] = int(period["duration_seconds"]) + duration
            period["energy_used"] = float(period["energy_used"]) + energy
            period["soc_used"] = float(period["soc_used"]) + soc_used
            period["soc_recovered"] = float(period["soc_recovered"]) + soc_recovered
            period["regenerated_energy"] = float(period["regenerated_energy"]) + regenerated
            if soc_recovered > 0.0 or regenerated > 0.0:
                period["regen_trip_count"] = int(period["regen_trip_count"]) + 1

        for trip in trips:
            if not isinstance(trip, dict):
                continue
            local_start = parse_local_date(trip.get("start_time"))
            if local_start is None:
                continue
            month_key = local_start.strftime("%Y-%m")
            year_key = local_start.strftime("%Y")
            if month_key in monthly_periods:
                add_trip(monthly_periods[month_key], trip)
            if year_key in yearly_periods:
                add_trip(yearly_periods[year_key], trip)

        # Journey count is intentionally derived from archived journeys only;
        # incomplete/current-day single-trip journeys are therefore not counted.
        for journey in journeys:
            start_value = getattr(journey, "start_time", None)
            local_start = parse_local_date(start_value)
            if local_start is None:
                continue
            month_key = local_start.strftime("%Y-%m")
            year_key = local_start.strftime("%Y")
            if month_key in monthly_periods:
                monthly_periods[month_key]["journey_count"] = (
                    int(monthly_periods[month_key]["journey_count"]) + 1
                )
            if year_key in yearly_periods:
                yearly_periods[year_key]["journey_count"] = (
                    int(yearly_periods[year_key]["journey_count"]) + 1
                )

        def serialize_period(period: dict[str, float | int]) -> dict[str, Any]:
            distance = float(period["distance"])
            energy = float(period["energy_used"])
            average_consumption = energy / distance * 100.0 if distance > 0 else 0.0
            return {
                "distance_km": round(distance, 1),
                "trip_count": int(period["trip_count"]),
                "journey_count": int(period["journey_count"]),
                "driving_duration_seconds": int(period["duration_seconds"]),
                "energy_used_kwh": round(energy, 2),
                "average_consumption_kwh_100km": round(average_consumption, 1),
                "soc_used": round(float(period["soc_used"]), 1),
                "soc_recovered": round(float(period["soc_recovered"]), 1),
                "regenerated_energy_kwh": round(float(period["regenerated_energy"]), 2),
                "regen_trip_count": int(period["regen_trip_count"]),
            }

        monthly_breakdown = {
            key: serialize_period(monthly_periods[key]) for key in month_keys
        }
        yearly_summary = {
            key: serialize_period(yearly_periods[key]) for key in yearly_keys
        }

        current = monthly_breakdown[current_month_key]
        self._value = current["distance_km"]
        self._attributes = {
            "month": current_month_key,
            "distance_month_km": current["distance_km"],
            "trip_count_month": current["trip_count"],
            "journey_count_month": current["journey_count"],
            "driving_duration_month_seconds": current["driving_duration_seconds"],
            "energy_used_month_kwh": current["energy_used_kwh"],
            "average_consumption_month_kwh_100km": current["average_consumption_kwh_100km"],
            "soc_used_month": current["soc_used"],
            "soc_recovered_month": current["soc_recovered"],
            "regenerated_energy_month_kwh": current["regenerated_energy_kwh"],
            "regen_trip_count_month": current["regen_trip_count"],
            "energy_semantics": "signed_net_battery_energy",
            "recuperation_semantics": "soc_net_gain",
            "monthly_breakdown": monthly_breakdown,
            "yearly_summary": yearly_summary,
        }

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._attributes


class FordTriplogChargeCountSensor(FordTriplogSensorBase):
    """Number of recorded charging sessions."""

    _attr_translation_key = "charge_count"
    _attr_unique_id = "ford_triplog_charge_count"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:counter"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            statistics.get("charge_count", 0)
            if statistics
            else 0
        )
class FordTriplogAverageChargeSocAddedSensor(FordTriplogSensorBase):
    """Average SOC added per charging session."""

    _attr_translation_key = "average_charge_soc_added"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_unique_id = "ford_triplog_average_charge_soc_added"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:battery-plus"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            statistics.get("average_soc_added")
            if statistics
            else None
        )
class FordTriplogAverageChargeDurationSensor(FordTriplogSensorBase):
    """Average charging duration."""

    _attr_translation_key = "average_charge_duration"
    _attr_unique_id = "ford_triplog_average_charge_duration"
    _attr_icon = "mdi:clock-outline"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        seconds = (
            statistics.get("average_charge_duration")
            if statistics
            else None
        )

        self._value = format_duration(seconds)

class FordTriplogAverageChargeStartSocSensor(FordTriplogSensorBase):
    """Average SOC at the start of charging sessions."""

    _attr_translation_key = "average_charge_start_soc"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_unique_id = "ford_triplog_average_charge_start_soc"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = ICON_SOC

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            statistics.get("average_start_soc")
            if statistics
            else None
        )

class FordTriplogAverageChargeEndSocSensor(FordTriplogSensorBase):
    """Average SOC at the end of charging sessions."""

    _attr_translation_key = "average_charge_end_soc"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_unique_id = "ford_triplog_average_charge_end_soc"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = ICON_SOC

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            statistics.get("average_end_soc")
            if statistics
            else None
        )

class FordTriplogAverageTripDistanceSensor(FordTriplogSensorBase):
    """Average trip distance."""

    _attr_translation_key = "average_trip_distance"
    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_unique_id = "ford_triplog_average_trip_distance"
    _attr_native_unit_of_measurement = UnitOfLength.KILOMETERS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:map-marker-distance"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            statistics.get("average_trip_distance_km")
            if statistics
            else None
        )

class FordTriplogAverageTripDurationSensor(FordTriplogSensorBase):
    """Average trip duration."""

    _attr_translation_key = "average_trip_duration"
    _attr_unique_id = "ford_triplog_average_trip_duration"
    _attr_icon = "mdi:clock-outline"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        seconds = (
            statistics.get("average_trip_duration_seconds")
            if statistics
            else None
        )

        self._value = format_duration(seconds)

class FordTriplogAverageTripEnergySensor(FordTriplogSensorBase):
    """Average trip energy used."""

    _attr_translation_key = "average_trip_energy"
    _attr_unique_id = "ford_triplog_average_trip_energy_used"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:lightning-bolt"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            statistics.get("average_trip_energy_used_kwh")
            if statistics
            else None
        )

class FordTriplogAverageTripSocUsedSensor(FordTriplogSensorBase):
    """Average SOC used per trip."""

    _attr_translation_key = "average_trip_soc_used"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_unique_id = "ford_triplog_average_trip_soc_used"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:battery-minus"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            statistics.get("average_trip_soc_used")
            if statistics
            else None
        )

class FordTriplogAverageTripConsumptionSensor(FordTriplogSensorBase):
    """Average trip consumption."""

    _attr_translation_key = "average_trip_consumption"
    _attr_unique_id = "ford_triplog_average_trip_consumption"
    _attr_native_unit_of_measurement = "kWh/100 km"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:ev-station"

    def update_values(
        self,
        statistics,
        last_trip,
        last_charge,
    ):
        self._value = (
            statistics.get("average_trip_consumption")
            if statistics
            else None
        )