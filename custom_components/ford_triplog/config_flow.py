"""
Ford Triplog

Track your Ford.

Configuration Flow.

Version: 2.7.0-beta.5-r4
Phase: 2.6 final release
Build: 27004
Release: Beta 5 / Release 4


"""

from __future__ import annotations

import json
import re
import sqlite3
from .date_input import parse_user_date, normalize_user_date

import logging

import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.components.http.auth import async_sign_path
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util

from .countries import COUNTRIES
from .currency import CONF_DEFAULT_CURRENCY, EUROPEAN_CURRENCIES, is_currency_code
from .pending_charging_site_storage import PendingChargingSiteStorage
from .user_charging_site_storage import UserChargingSiteStorage
from .user_place_storage import (
    FordTriplogUserPlaceStorage,
    DEFAULT_USER_PLACE_RADIUS_M,
    UserPlaceDuplicateError,
)
from .receipt_storage import FordTriplogReceiptStorage
from .ocr_client import (
    FordTriplogOCRAuthenticationError,
    FordTriplogOCRClient,
    FordTriplogOCRConnectionError,
    FordTriplogOCRResponseError,
)
from .osrm_client import (
    FordTriplogOSRMClient,
    FordTriplogOSRMConnectionError,
    FordTriplogOSRMResponseError,
)

from .export import FordTriplogExporter
from .database import FordTriplogDatabase
from .route_rebuilder import FordTriplogRouteRebuilder
from .home_tariff_storage import FordTriplogHomeTariffStorage
from .zone_tariff_storage import ZoneTariffStorage
from .charging_costs import FordTriplogChargingCostCalculator
from .vehicle_financing import FordTriplogVehicleFinancingStorage, calculate_leasing_summary
from .vehicle_document import FordTriplogVehicleDocumentStorage, extract_vehicle_registration_fields, render_vehicle_registration_png
from .vehicle_warranty import FordTriplogVehicleWarrantyStorage, warranty_end_date
from .vehicle_insurance import FordTriplogVehicleInsuranceStorage, extract_insurance_fields
from .vehicle_tax import FordTriplogVehicleTaxStorage
from .vehicle_expense import FordTriplogVehicleExpenseStorage
from .expense_receipt_parser import (
    extract_expense_fields,
    compare_receipt_registration,
)
from .expense_dialog import expense_sort_key, format_expense_choice
from .financing_document import (
    FordTriplogFinancingDocumentStorage,
    extract_financing_fields,
    extract_pdf_text,
    render_pdf_page_png,
)

from .vehicle_identity import (
    FordTriplogVehicleIdentity,
    async_detect_vehicle_identity,
)
from .vehicle_context import (
    get_selected_vehicle_id,
    get_vehicle_runtime,
    iter_vehicle_runtimes,
    set_selected_vehicle_id,
)

from .services import (
    async_download_charging_database,
    async_import_charging_site_database,
)

from .const import (
    CONF_CHARGING,
    CONF_IGNITION,
    CONF_LAST_CHARGE,
    CONF_OUTSIDE_TEMPERATURE,
    CONF_OUTSIDE_TEMPERATURE_OPEN_METEO,
    CONF_ODOMETER,
    CONF_SMART_TRIP,
    CONF_SMART_TRIP_TIMEOUT,
    CONF_SOC,
    CONF_TRACKER,
    CONF_BATTERY_CAPACITY,
    CONF_VEHICLE_ID,
    CONF_VEHICLE_NAME,
    CONF_VEHICLE_TEST_ALIAS,
    CONF_VEHICLE_ALIAS_OF,
    DEFAULT_BATTERY_CAPACITY_KWH,
    CONF_ROUTE_TRACKER_ENABLED,
    CONF_ROUTE_SOURCE_TYPE,
    CONF_ROUTE_LATITUDE_ENTITY,
    CONF_ROUTE_LONGITUDE_ENTITY,
    CONF_ROUTE_GEOCODED_ENTITY,
    CONF_ROUTE_DEVICE_TRACKER_ENTITY,
    CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY,
    ROUTE_SOURCE_ABRP,
    ROUTE_SOURCE_HA_GEOCODED,
    ROUTE_SOURCE_HA_DEVICE_TRACKER,
    CONF_OSRM_ENABLED,
    CONF_OSRM_URL,
    CONF_OSRM_MATCH_RADIUS,
    CONF_OSRM_MIN_TRIP_DISTANCE_KM,
    DEFAULT_OSRM_ENABLED,
    DEFAULT_OSRM_URL,
    DEFAULT_OSRM_MATCH_RADIUS,
    DEFAULT_OSRM_MIN_TRIP_DISTANCE_KM,
    CONF_JOURNEY_HOME_ZONE,
    CONF_JOURNEY_HOME_TIMEOUT,
    CONF_JOURNEY_MAX_GAP_HOURS,
    DEFAULT_JOURNEY_HOME_ZONE,
    DEFAULT_JOURNEY_HOME_TIMEOUT,
    DEFAULT_JOURNEY_MAX_GAP_HOURS,
    DOMAIN,
    NAME,
    STORAGE_DIR,
    VERSION as FORD_TRIPLOG_VERSION,
)


CONF_CREATE_TEST_VEHICLE = "create_test_vehicle"
CONF_STANDALONE_TEST_VEHICLE = "standalone_test_vehicle"
CONF_RECOVERY_VEHICLE = "recovery_vehicle"
CONF_RECOVERY_CONFIRM = "recovery_confirm"

CONF_CHARGING_SITE_FILE = "charging_site_file"
CONF_CHARGING_SITE_COUNTRY = "charging_site_country"
CHARGING_SITE_DATABASE_BACK = "__back__"
CONF_USER_CHARGING_SITE_SELECTION = "user_charging_site_selection"
CONF_USER_CHARGING_SITE_NAME = "name"
CONF_USER_CHARGING_SITE_STREET = "street"
CONF_USER_CHARGING_SITE_HOUSE_NUMBER = "house_number"
CONF_USER_CHARGING_SITE_POSTCODE = "postcode"
CONF_USER_CHARGING_SITE_CITY = "city"
CONF_USER_CHARGING_SITE_COUNTRY = "country"
CONF_USER_CHARGING_SITE_LATITUDE = "latitude"
CONF_USER_CHARGING_SITE_LONGITUDE = "longitude"
CONF_USER_CHARGING_SITE_RADIUS = "radius"
CONF_USER_CHARGING_SITE_TYPE = "type"
CONF_USER_CHARGING_SITE_POWER = "power_kw"
CONF_USER_CHARGING_SITE_CAPACITY = "capacity"
CONF_USER_CHARGING_SITE_CONNECTORS = "connectors"
CONF_USER_CHARGING_SITE_OPERATOR = "operator"
CONF_USER_CHARGING_SITE_NETWORK = "network"
CONF_USER_CHARGING_SITE_BRAND = "brand"
CONF_USER_CHARGING_SITE_NOTES = "notes"
CONF_USER_CHARGING_SITE_ACTION = "action"
USER_CHARGING_SITE_NEW = "__new__"
USER_CHARGING_SITE_PENDING = "__pending__"
USER_CHARGING_SITE_BACK = "__back__"

CONF_USER_PLACE_SELECTION = "user_place_selection"
CONF_USER_PLACE_NAME = "name"
CONF_USER_PLACE_CATEGORY = "category"
CONF_USER_PLACE_DESCRIPTION = "description"
CONF_USER_PLACE_LATITUDE = "latitude"
CONF_USER_PLACE_LONGITUDE = "longitude"
CONF_USER_PLACE_RADIUS = "radius_m"
CONF_USER_PLACE_ICON = "icon"
CONF_USER_PLACE_ACTION = "action"
USER_PLACE_BACK = "__back__"
USER_PLACE_ACTION_SAVE = "save"
USER_PLACE_ACTION_DELETE = "delete"
USER_PLACE_ACTION_BACK = "back"

USER_PLACE_ICON_OPTIONS = [
    selector.SelectOptionDict(value="", label="Kein Icon"),
    selector.SelectOptionDict(value="mdi:briefcase", label="Arbeit"),
    selector.SelectOptionDict(value="mdi:office-building", label="Büro"),
    selector.SelectOptionDict(value="mdi:cart", label="Einkaufen"),
    selector.SelectOptionDict(value="mdi:store", label="Geschäft"),
    selector.SelectOptionDict(value="mdi:silverware-fork-knife", label="Restaurant"),
    selector.SelectOptionDict(value="mdi:coffee", label="Café"),
    selector.SelectOptionDict(value="mdi:account-tie", label="Kunde"),
    selector.SelectOptionDict(value="mdi:home", label="Zuhause"),
    selector.SelectOptionDict(value="mdi:walk", label="Freizeit"),
    selector.SelectOptionDict(value="mdi:run", label="Sport"),
    selector.SelectOptionDict(value="mdi:parking", label="Parken"),
    selector.SelectOptionDict(value="mdi:bed", label="Übernachtung"),
    selector.SelectOptionDict(value="mdi:ev-station", label="Laden"),
    selector.SelectOptionDict(value="mdi:map-marker", label="Sonstiger Ort"),
]

CONF_CHARGE_SELECTION = "charge_selection"
CONF_CHARGE_COST_TOTAL = "cost_total"
CONF_CHARGE_CURRENCY = "currency"
CONF_CHARGE_ENERGY_BILLED_KWH = "energy_billed_kwh"
CONF_CHARGE_ENERGY_COST = "energy_cost"
CONF_CHARGE_SESSION_FEE = "session_fee"
CONF_CHARGE_TIME_FEE = "time_fee"
CONF_CHARGE_BLOCKING_FEE = "blocking_fee"
CONF_CHARGE_PARKING_FEE = "parking_fee"
CONF_CHARGE_OTHER_COST = "other_cost"
CONF_CHARGE_ACTION = "action"
CONF_CHARGE_DELETE_SELECTION = "charge_delete_selection"
CONF_CHARGE_DELETE_CONFIRM = "confirm"

CONF_HOME_TARIFF_ENABLED = "home_tariff_enabled"
CONF_HOME_TARIFF_SUMMER_PRICE = "home_tariff_summer_price"
CONF_HOME_TARIFF_WINTER_PRICE = "home_tariff_winter_price"
CONF_HOME_TARIFF_CURRENCY = "home_tariff_currency"
CONF_HOME_TARIFF_PERIODS = "home_tariff_periods"
CONF_HOME_TARIFF_SELECTION = "home_tariff_selection"
CONF_HOME_TARIFF_YEAR = "home_tariff_year"
CONF_HOME_TARIFF_VALID_FROM = "home_tariff_valid_from"
CONF_HOME_TARIFF_VALID_TO = "home_tariff_valid_to"
CONF_HOME_TARIFF_PRICE = "home_tariff_price_per_kwh"
CONF_HOME_TARIFF_ACTION = "home_tariff_action"
HOME_TARIFF_ACTION_SAVE = "save"
HOME_TARIFF_ACTION_DELETE = "delete"
HOME_TARIFF_ACTION_BACK = "back"
HOME_TARIFF_SELECTION_BACK = "__back__"

CHARGE_ACTION_SAVE = "save"
CHARGE_ACTION_CLEAR = "clear"
CHARGE_ACTION_ADD_RECEIPT = "add_receipt"

CONF_PAUSE_SELECTION = "pause_selection"
CONF_PAUSE_CATEGORY = "category"
CONF_PAUSE_TITLE = "title"
CONF_PAUSE_NOTE = "note"
CONF_PAUSE_LOCATION = "location"
CONF_PAUSE_COST_TOTAL = "cost_total"
CONF_PAUSE_CURRENCY = "currency"
CONF_PAUSE_ACTION = "action"

PAUSE_ACTION_SAVE = "save"
PAUSE_ACTION_CLEAR = "clear"
PAUSE_ACTION_BACK = "back"
SELECTION_BACK = "__back__"

CONF_RECEIPT_TARGET_TYPE = "target_type"
CONF_RECEIPT_TARGET = "target"
CONF_RECEIPT_FILE = "receipt_file"
CONF_RECEIPT_NOTE = "note"
CONF_RECEIPT_SELECTION = "receipt_selection"
CONF_RECEIPT_OCR_SELECTION = "receipt_ocr_selection"
CONF_RECEIPT_LIST_SELECTION = "receipt_list_selection"
CONF_RECEIPT_APPLY_SELECTION = "receipt_apply_selection"
CONF_RECEIPT_APPLY_ENERGY = "receipt_apply_energy"
CONF_RECEIPT_APPLY_TOTAL = "receipt_apply_total"
CONF_RECEIPT_APPLY_CURRENCY = "receipt_apply_currency"
CONF_USER_PARSER_NAME = "user_parser_name"
CONF_USER_PARSER_MATCH_TEXT = "user_parser_match_text"
CONF_USER_PARSER_PROVIDER = "user_parser_provider"
CONF_USER_PARSER_LOCATION = "user_parser_location"
CONF_USER_PARSER_ENERGY = "user_parser_energy"
CONF_USER_PARSER_DURATION = "user_parser_duration"
CONF_USER_PARSER_CURRENT = "user_parser_current"
CONF_USER_PARSER_VOLTAGE = "user_parser_voltage"
CONF_USER_PARSER_POWER = "user_parser_power"
CONF_USER_PARSER_TEMPERATURE = "user_parser_temperature"
CONF_OCR_ENABLED = "ocr_enabled"
CONF_OCR_URL = "ocr_url"
CONF_OCR_API_KEY = "ocr_api_key"
CONF_OCR_TIMEOUT = "ocr_timeout"
CONF_RECEIPT_DETAIL_ACTION = "receipt_detail_action"
RECEIPT_DETAIL_OPEN = "open"
RECEIPT_DETAIL_DELETE = "delete"
RECEIPT_DETAIL_BACK = "back"
RECEIPT_TARGET_PAUSE = "pause"
RECEIPT_TARGET_CHARGE = "charge"

CONF_EXPORT_START_DATE = "start_date"
CONF_EXPORT_END_DATE = "end_date"
CONF_VEHICLE_CONTEXT = "vehicle_context"


_LOGGER = logging.getLogger(__name__)

def _ford_triplog_entities(hass, domains: set[str] | None = None) -> list[str]:
    """Return Ford Triplog entities that must not be selectable as inputs."""
    registry = er.async_get(hass)
    return sorted(
        entry.entity_id
        for entry in registry.entities.values()
        if entry.platform == DOMAIN
        and (domains is None or entry.domain in domains)
    )


def _contains_ford_triplog_input(
    hass,
    values: dict[str, Any],
    keys: tuple[str, ...],
) -> bool:
    """Return whether submitted input references a Ford Triplog entity."""
    registry = er.async_get(hass)
    for key in keys:
        entity_id = values.get(key)
        if not entity_id:
            continue
        entry = registry.async_get(str(entity_id))
        if entry is not None and entry.platform == DOMAIN:
            return True
    return False

class FordTriplogConfigFlow(
    config_entries.ConfigFlow,
    domain=DOMAIN,
):
    """Handle Ford Triplog configuration."""

    VERSION = 1
    INTEGRATION_VERSION = FORD_TRIPLOG_VERSION

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> OptionsFlow:
        """Return the options flow."""
        return FordTriplogOptionsFlow(config_entry)

    def _find_configured_vehicle_entry(
        self,
        identity: FordTriplogVehicleIdentity,
    ) -> ConfigEntry | None:
        """Return an already configured primary vehicle with this identity."""

        wanted_vin = str(identity.vin or "").strip().upper()
        wanted_unique = identity.unique_key

        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if wanted_unique and entry.unique_id == wanted_unique:
                return entry

            runtime = self.hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
            if not isinstance(runtime, dict):
                continue

            runtime_identity = runtime.get("vehicle_identity")
            runtime_vehicle = runtime.get("vehicle") or {}
            current_vin = str(
                getattr(runtime_identity, "vin", None)
                or runtime_vehicle.get("vin")
                or ""
            ).strip().upper()
            if wanted_vin and current_vin == wanted_vin:
                # Ignore an already-created test alias. The duplicate prompt
                # refers to the primary physical vehicle.
                if bool((entry.data or {}).get(CONF_VEHICLE_TEST_ALIAS, False)):
                    continue
                return entry

        return None

    @staticmethod
    def _source_display_name(source: str | None) -> str:
        """Return a concise source label for config-entry titles."""

        value = str(source or "").strip()
        normalized = value.lower()
        if normalized == "fordconnect_query":
            return "Ford Connect"
        if normalized == "fordpass":
            return "FordPass"
        return value or "Quelle"

    async def _async_create_vehicle_entry(
        self,
        user_input: dict[str, Any],
        identity: FordTriplogVehicleIdentity,
        *,
        test_alias: bool = False,
        alias_of_vehicle_id: int | None = None,
    ) -> ConfigFlowResult:
        """Create one Ford Triplog vehicle ConfigEntry."""

        entry_data = dict(user_input)
        entry_data.setdefault(
            CONF_BATTERY_CAPACITY,
            DEFAULT_BATTERY_CAPACITY_KWH,
        )

        detected_name = str(identity.name or identity.model or "").strip()
        source_label = self._source_display_name(identity.source)

        if test_alias:
            entry_data[CONF_VEHICLE_TEST_ALIAS] = True
            if alias_of_vehicle_id is not None:
                entry_data[CONF_VEHICLE_ALIAS_OF] = int(alias_of_vehicle_id)

            if detected_name:
                entry_data.setdefault(
                    CONF_VEHICLE_NAME,
                    f"{detected_name} ({source_label})",
                )

            stable_source = str(identity.source or "source").strip().lower()
            stable_device = str(
                identity.device_id
                or identity.entity_id
                or "vehicle"
            ).strip().lower()
            vin_part = str(identity.vin or "unknown").strip().lower()
            unique_id = f"vehicle-test:{vin_part}:{stable_source}:{stable_device}"
        else:
            if detected_name:
                entry_data.setdefault(CONF_VEHICLE_NAME, detected_name)
            unique_id = (
                f"standalone-test:{entry_data['standalone_test_id']}"
                if entry_data.get(CONF_STANDALONE_TEST_VEHICLE)
                else identity.unique_key or (
                    f"entity:{str(user_input.get(CONF_IGNITION) or '').lower()}"
                )
            )

        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()

        configured_name = str(
            entry_data.get(CONF_VEHICLE_NAME)
            or detected_name
            or NAME
        ).strip()
        title = f"{NAME} – {configured_name}" if configured_name else NAME
        return self.async_create_entry(title=title, data=entry_data)

    async def _async_available_recovery_snapshots(self) -> list[dict[str, Any]]:
        """Return stored vehicle configurations not owned by a ConfigEntry."""

        base_path = Path(self.hass.config.path(".storage", STORAGE_DIR))
        db_path = base_path / "ford_triplog.db"
        if not db_path.exists():
            return []

        database = FordTriplogDatabase(self.hass, base_path, 1)
        snapshots = await database.async_list_config_snapshots()

        configured_vehicle_ids: set[int] = set()
        configured_unique_ids: set[str] = set()
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            merged = {**entry.data, **entry.options}
            raw_vehicle_id = merged.get(CONF_VEHICLE_ID)
            try:
                configured_vehicle_ids.add(int(raw_vehicle_id))
            except (TypeError, ValueError):
                if entry.unique_id in (None, DOMAIN):
                    configured_vehicle_ids.add(1)
            if entry.unique_id:
                configured_unique_ids.add(str(entry.unique_id))

        return [
            snapshot
            for snapshot in snapshots
            if int(snapshot.get("vehicle_id") or 0)
            not in configured_vehicle_ids
            and (
                not snapshot.get("entry_unique_id")
                or str(snapshot.get("entry_unique_id"))
                not in configured_unique_ids
            )
        ]

    @staticmethod
    def _recovery_snapshot_label(snapshot: dict[str, Any]) -> str:
        """Return a concise human-readable recovery selector label."""

        vehicle_id = int(snapshot.get("vehicle_id") or 0)
        name = str(
            snapshot.get("name")
            or snapshot.get("model")
            or snapshot.get("entry_title")
            or f"Vehicle {vehicle_id}"
        ).strip()
        vin = str(snapshot.get("vin") or "").strip()
        source = FordTriplogConfigFlow._source_display_name(
            snapshot.get("source")
        )
        parts = [name]
        if vin:
            parts.append(vin)
        if source:
            parts.append(source)
        parts.append(f"ID {vehicle_id}")
        return " · ".join(parts)

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Offer recovery when an unclaimed vehicle snapshot exists."""

        if user_input is not None:
            return await self.async_step_new_vehicle(user_input)

        snapshots = await self._async_available_recovery_snapshots()
        if snapshots:
            self._recovery_snapshots = {
                str(snapshot["vehicle_id"]): snapshot
                for snapshot in snapshots
            }
            return self.async_show_menu(
                step_id="user",
                menu_options=[
                    "recover_vehicle",
                    "new_vehicle",
                ],
            )

        return await self.async_step_new_vehicle()

    async def async_step_new_vehicle(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle normal configuration of a new vehicle."""

        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input.get(CONF_STANDALONE_TEST_VEHICLE, False) and any(
                not user_input.get(key) for key in (CONF_IGNITION, CONF_ODOMETER, CONF_TRACKER)
            ):
                errors["base"] = "missing_vehicle_sources"
                return self.async_show_form(step_id="new_vehicle", data_schema=self._build_schema(), errors=errors)
            if _contains_ford_triplog_input(
                self.hass,
                user_input,
                (CONF_IGNITION, CONF_ODOMETER, CONF_TRACKER, CONF_SOC, CONF_CHARGING),
            ):
                errors["base"] = "ford_triplog_entity_not_allowed"
            else:
                if user_input.get(CONF_STANDALONE_TEST_VEHICLE, False):
                    # No real vehicle source or VIN is needed for a sandbox entry.
                    # A random UUID gives every test vehicle its own DB identity.
                    from uuid import uuid4
                    test_data = dict(user_input)
                    test_data[CONF_VEHICLE_NAME] = f"TEST Dynamic {uuid4().hex[:6]}"
                    test_data["standalone_test_id"] = uuid4().hex
                    identity = async_detect_vehicle_identity(self.hass, {})
                    return await self._async_create_vehicle_entry(test_data, identity)
                identity = async_detect_vehicle_identity(
                    self.hass,
                    user_input,
                )
                duplicate = self._find_configured_vehicle_entry(identity)
                if duplicate is not None and identity.vin:
                    self._pending_vehicle_input = dict(user_input)
                    self._pending_vehicle_identity = identity
                    self._pending_duplicate_entry_id = duplicate.entry_id
                    return await self.async_step_duplicate_vehicle()

                return await self._async_create_vehicle_entry(
                    user_input,
                    identity,
                )

        return self.async_show_form(
            step_id="new_vehicle",
            data_schema=self._build_schema(),
            errors=errors,
        )

    async def async_step_recover_vehicle(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select a stored vehicle configuration for recovery."""

        snapshots = await self._async_available_recovery_snapshots()
        snapshot_map = {
            str(snapshot["vehicle_id"]): snapshot
            for snapshot in snapshots
        }
        self._recovery_snapshots = snapshot_map

        if not snapshot_map:
            return await self.async_step_new_vehicle()

        errors: dict[str, str] = {}
        if user_input is not None:
            selected = str(user_input.get(CONF_RECOVERY_VEHICLE) or "")
            snapshot = snapshot_map.get(selected)
            if snapshot is None:
                errors["base"] = "recovery_snapshot_missing"
            else:
                self._pending_recovery_snapshot = snapshot
                return await self.async_step_recover_vehicle_confirm()

        options = [
            selector.SelectOptionDict(
                value=vehicle_id,
                label=self._recovery_snapshot_label(snapshot),
            )
            for vehicle_id, snapshot in snapshot_map.items()
        ]

        return self.async_show_form(
            step_id="recover_vehicle",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_RECOVERY_VEHICLE,
                        default=options[0]["value"],
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_recover_vehicle_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Confirm and recreate a ConfigEntry from its SQLite snapshot."""

        snapshot = getattr(self, "_pending_recovery_snapshot", None)
        if not isinstance(snapshot, dict):
            return await self.async_step_recover_vehicle()

        vehicle_id = int(snapshot.get("vehicle_id") or 0)
        if vehicle_id < 1:
            return self.async_abort(reason="recovery_snapshot_missing")

        if user_input is not None:
            if not bool(user_input.get(CONF_RECOVERY_CONFIRM, False)):
                self._pending_recovery_snapshot = None
                return await self.async_step_user()

            recovered_data = dict(snapshot.get("data") or {})
            recovered_data.update(dict(snapshot.get("options") or {}))
            recovered_data[CONF_VEHICLE_ID] = vehicle_id

            recovered_name = str(
                recovered_data.get(CONF_VEHICLE_NAME)
                or snapshot.get("name")
                or snapshot.get("model")
                or ""
            ).strip()
            if recovered_name:
                recovered_data[CONF_VEHICLE_NAME] = recovered_name

            unique_id = str(
                snapshot.get("entry_unique_id")
                or (
                    f"vehicle:{str(snapshot.get('vin')).strip().lower()}"
                    if snapshot.get("vin")
                    else ""
                )
            ).strip()
            if unique_id:
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()

            title = str(snapshot.get("entry_title") or "").strip()
            if not title:
                title = (
                    f"{NAME} – {recovered_name}"
                    if recovered_name
                    else NAME
                )

            _LOGGER.warning(
                "Recovering Ford Triplog ConfigEntry from SQLite snapshot: "
                "vehicle_id=%s vin=%s snapshot_build=%s",
                vehicle_id,
                snapshot.get("vin") or "unknown",
                snapshot.get("integration_build") or "unknown",
            )
            self._pending_recovery_snapshot = None
            return self.async_create_entry(
                title=title,
                data=recovered_data,
            )

        return self.async_show_form(
            step_id="recover_vehicle_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_RECOVERY_CONFIRM,
                        default=False,
                    ): selector.BooleanSelector(),
                }
            ),
            description_placeholders={
                "vehicle": self._recovery_snapshot_label(snapshot),
                "vin": str(snapshot.get("vin") or "—"),
                "source": self._source_display_name(snapshot.get("source")),
                "updated_at": str(snapshot.get("updated_at") or "—"),
                "snapshot_version": str(
                    snapshot.get("integration_version") or "—"
                ),
                "snapshot_build": str(
                    snapshot.get("integration_build") or "—"
                ),
            },
        )

    async def async_step_duplicate_vehicle(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle an already configured VIN."""

        pending_input = getattr(self, "_pending_vehicle_input", None)
        identity = getattr(self, "_pending_vehicle_identity", None)
        duplicate_entry_id = getattr(self, "_pending_duplicate_entry_id", None)
        duplicate_entry = (
            self.hass.config_entries.async_get_entry(duplicate_entry_id)
            if duplicate_entry_id
            else None
        )

        if not isinstance(pending_input, dict) or not isinstance(
            identity,
            FordTriplogVehicleIdentity,
        ):
            return self.async_abort(reason="duplicate_vehicle_context_lost")

        existing_vehicle_id = None
        existing_name = duplicate_entry.title if duplicate_entry is not None else NAME
        if duplicate_entry is not None:
            try:
                existing_vehicle_id = int(
                    (duplicate_entry.data or {}).get(CONF_VEHICLE_ID)
                )
            except (TypeError, ValueError):
                existing_vehicle_id = None

        if existing_vehicle_id is None and duplicate_entry is not None:
            runtime = self.hass.data.get(DOMAIN, {}).get(
                duplicate_entry.entry_id,
                {},
            )
            try:
                existing_vehicle_id = int(runtime.get("vehicle_id"))
            except (TypeError, ValueError, AttributeError):
                existing_vehicle_id = None

        if user_input is not None:
            if not bool(user_input.get(CONF_CREATE_TEST_VEHICLE, False)):
                return self.async_abort(
                    reason="vehicle_already_configured",
                    description_placeholders={
                        "vehicle": existing_name,
                    },
                )

            result = await self._async_create_vehicle_entry(
                pending_input,
                identity,
                test_alias=True,
                alias_of_vehicle_id=existing_vehicle_id,
            )
            self._pending_vehicle_input = None
            self._pending_vehicle_identity = None
            self._pending_duplicate_entry_id = None
            return result

        return self.async_show_form(
            step_id="duplicate_vehicle",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CREATE_TEST_VEHICLE,
                        default=False,
                    ): selector.BooleanSelector(),
                }
            ),
            description_placeholders={
                "vin": str(identity.vin or "—"),
                "vehicle": existing_name,
                "source": self._source_display_name(identity.source),
            },
        )

    def _build_schema(self) -> vol.Schema:
        """Return configuration schema."""
        blocked_sensors = _ford_triplog_entities(self.hass, {"sensor"})
        blocked_trackers = _ford_triplog_entities(self.hass, {"device_tracker"})

        # Optional selectors for all source entities. Normal vehicles are
        # validated below; standalone test vehicles need no source entities.
        return vol.Schema(
            {
                vol.Required(CONF_STANDALONE_TEST_VEHICLE, default=False): selector.BooleanSelector(),
                vol.Optional(CONF_IGNITION): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="sensor", exclude_entities=blocked_sensors)
                ),
                vol.Optional(CONF_ODOMETER): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="sensor", exclude_entities=blocked_sensors)
                ),
                vol.Optional(CONF_TRACKER): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="device_tracker", exclude_entities=blocked_trackers)
                ),
                vol.Optional(CONF_SOC): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="sensor", exclude_entities=blocked_sensors)
                ),
                vol.Optional(CONF_CHARGING): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="sensor", exclude_entities=blocked_sensors)
                ),
                vol.Required(CONF_SMART_TRIP, default=True): selector.BooleanSelector(),
                vol.Required(CONF_SMART_TRIP_TIMEOUT, default=300): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=30,
                        max=900,
                        step=10,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
        )


def _financing_add_months_iso(start_date: str, months: int) -> str:
    """Return ISO date after adding whole calendar months."""
    import calendar
    from datetime import date as _date
    value = parse_user_date(start_date)
    total = value.year * 12 + (value.month - 1) + int(months)
    year, month0 = divmod(total, 12)
    month = month0 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return _date(year, month, day).isoformat()


class FordTriplogOptionsFlow(OptionsFlow):
    """Ford Triplog options."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize options flow."""

        self._config_entry = config_entry
        self._options = {
            **config_entry.data,
            **config_entry.options,
        }
        self._import_result: dict[str, str] = {}
        self._download_result: dict[str, str] = {}
        self._download_task: asyncio.Task[None] | None = None
        self._download_error: str | None = None
        self._download_country_code: str | None = None
        self._download_started: float | None = None
        self._user_charging_site_storage: UserChargingSiteStorage | None = None
        self._pending_charging_site_storage: PendingChargingSiteStorage | None = None
        self._selected_user_charging_site: dict[str, Any] | None = None
        self._selected_pending_charging_site: dict[str, Any] | None = None
        self._user_place_storage: FordTriplogUserPlaceStorage | None = None
        self._selected_user_place: dict[str, Any] | None = None
        self._charging_site_translations: dict[str, str] | None = None
        self._journey_result: dict[str, str] = {}
        self._trip_result: dict[str, str] = {}
        self._route_result: dict[str, str] = {}
        self._selected_charge_id: str | None = None
        self._charge_result: dict[str, str] = {}
        self._charge_translations: dict[str, str] | None = None
        self._selected_pause_journey_id: str | None = None
        self._selected_pause_id: str | None = None
        self._pause_result: dict[str, str] = {}
        self._pause_translations: dict[str, str] | None = None
        self._receipt_target_type: str | None = None
        self._receipt_result: dict[str, str] = {}
        self._selected_receipt_id: str | None = None
        self._selected_charge_receipt_action: str | None = None
        self._selected_receipt_url: str | None = None
        self._receipt_ocr_result: dict[str, str] = {}
        self._ocr_connection_result: dict[str, str] = {}
        self._osrm_connection_result: dict[str, str] = {}
        self._selected_apply_receipt_id: str | None = None
        self._receipt_apply_result: dict[str, str] = {}
        self._ui_translations: dict[str, str] | None = None
        self._route_tracker_draft: dict[str, Any] = {}
        self._export_result: dict[str, str] = {}
        self._selected_export_url: str | None = None
        self._export_kind: str = "trips"
        self._vehicle_context_id: int | None = None
        self._selected_home_tariff_index: int | None = None
        self._home_tariff_translations: dict[str, str] | None = None
        self._home_tariff_storage: FordTriplogHomeTariffStorage | None = None
        self._home_tariff_periods_cache: list[dict[str, Any]] | None = None
        self._vehicle_financing_storage: FordTriplogVehicleFinancingStorage | None = None
        self._selected_financing_id: int | None = None
        self._financing_prefill: dict[str, Any] = {}
        self._financing_document: dict[str, Any] = {}
        self._selected_financing_document_url: str | None = None
        self._vehicle_registration_prefill: dict[str, Any] = {}
        self._vehicle_registration_document: dict[str, Any] = {}
        self._selected_vehicle_document_url: str | None = None
        self._vehicle_insurance_storage: FordTriplogVehicleInsuranceStorage | None = None
        self._vehicle_tax_storage: FordTriplogVehicleTaxStorage | None = None
        self._vehicle_expense_storage: FordTriplogVehicleExpenseStorage | None = None
        self._selected_expense_id: int | None = None
        self._expense_group: str | None = None
        self._expense_prefill: dict[str, Any] = {}
        self._expense_recognition_status: str = ""
        self._expense_receipt_plate: str = ""
        self._expense_receipt_model: str = ""
        self._selected_insurance_id: int | None = None
        self._insurance_prefill: dict[str, Any] = {}

    def _origin_vehicle_id(self) -> int:
        """Return the vehicle id of the ConfigEntry that opened this flow."""

        runtime_data = self.hass.data.get(DOMAIN, {}).get(
            self._config_entry.entry_id,
            {},
        )
        raw_vehicle_id = (
            runtime_data.get("vehicle_id")
            or self._config_entry.options.get(CONF_VEHICLE_ID)
            or self._config_entry.data.get(CONF_VEHICLE_ID)
            or 1
        )
        try:
            vehicle_id = int(raw_vehicle_id)
        except (TypeError, ValueError):
            vehicle_id = 1
        return max(1, vehicle_id)

    def _ensure_vehicle_context_id(self) -> int:
        """Return the vehicle context locked to this options flow.

        The shared dashboard selector initializes a new options flow, but once
        the flow has started its vehicle must remain stable. Otherwise a
        dashboard/context change can make an already selected trip, charge or
        receipt resolve against another vehicle runtime.
        """

        if self._vehicle_context_id is not None:
            selected = int(self._vehicle_context_id)
            if get_vehicle_runtime(self.hass, selected) is not None:
                return selected
            self._vehicle_context_id = None

        selected = get_selected_vehicle_id(
            self.hass,
            fallback=self._origin_vehicle_id(),
        )
        self._vehicle_context_id = int(selected or self._origin_vehicle_id())
        return self._vehicle_context_id

    def _get_context_runtime_data(self) -> dict[str, Any]:
        """Return runtime data for the currently selected vehicle context."""

        vehicle_id = self._ensure_vehicle_context_id()
        resolved = get_vehicle_runtime(self.hass, vehicle_id)
        if resolved is None:
            runtime_data = self.hass.data.get(DOMAIN, {}).get(
                self._config_entry.entry_id,
                {},
            )
            if not isinstance(runtime_data, dict):
                raise HomeAssistantError("Vehicle runtime is not initialized")
            return runtime_data
        return resolved[1]

    def _get_context_entry_id(self) -> str:
        """Return the ConfigEntry id for the selected vehicle context."""

        vehicle_id = self._ensure_vehicle_context_id()
        resolved = get_vehicle_runtime(self.hass, vehicle_id)
        if resolved is None:
            return self._config_entry.entry_id
        return resolved[0]

    def _get_context_config_entry(self) -> ConfigEntry:
        """Return the ConfigEntry that owns the selected vehicle."""

        entry_id = self._get_context_entry_id()
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if entry is None:
            raise HomeAssistantError("Vehicle ConfigEntry is not available")
        return entry

    def _get_context_config(self) -> dict[str, Any]:
        """Return merged data/options for the selected vehicle."""

        runtime_data = self._get_context_runtime_data()
        runtime_config = runtime_data.get("config")
        if isinstance(runtime_config, dict):
            return dict(runtime_config)

        entry = self._get_context_config_entry()
        return {**entry.data, **entry.options}

    def _context_vehicle_name(self) -> str:
        """Return the display name of the currently selected vehicle."""

        vehicle_id = self._ensure_vehicle_context_id()
        runtime_data = self._get_context_runtime_data()
        vehicle = runtime_data.get("vehicle") or {}
        config = self._get_context_config()
        entry = self._get_context_config_entry()
        return str(
            config.get(CONF_VEHICLE_NAME)
            or vehicle.get("name")
            or vehicle.get("model")
            or entry.title
            or f"Vehicle {vehicle_id}"
        )

    def _vehicle_context_options(self) -> list[selector.SelectOptionDict]:
        """Return loaded vehicles as selector options."""

        options: list[selector.SelectOptionDict] = []
        for vehicle_id, entry_id, runtime_data in iter_vehicle_runtimes(self.hass):
            vehicle = runtime_data.get("vehicle") or {}
            config = runtime_data.get("config") or {}
            entry = self.hass.config_entries.async_get_entry(entry_id)
            label = str(
                config.get(CONF_VEHICLE_NAME)
                or vehicle.get("name")
                or vehicle.get("model")
                or (entry.title if entry is not None else "")
                or f"Vehicle {vehicle_id}"
            )
            vin = str(vehicle.get("vin") or "").strip()
            if vin:
                label = f"{label} · {vin}"
            options.append(
                selector.SelectOptionDict(
                    value=str(vehicle_id),
                    label=label,
                )
            )

        if not options:
            vehicle_id = self._origin_vehicle_id()
            options.append(
                selector.SelectOptionDict(
                    value=str(vehicle_id),
                    label=f"Vehicle {vehicle_id}",
                )
            )
        return options

    def _reset_vehicle_context_state(self) -> None:
        """Clear selections that must never leak between vehicles."""

        self._selected_charge_id = None
        self._selected_pause_journey_id = None
        self._selected_pause_id = None
        self._selected_receipt_id = None
        self._selected_charge_receipt_action = None
        self._selected_apply_receipt_id = None
        self._route_tracker_draft = {}
        self._user_place_storage = None
        self._vehicle_financing_storage = None
        self._vehicle_insurance_storage = None
        self._vehicle_tax_storage = None
        self._vehicle_expense_storage = None

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the Ford Triplog options menu."""

        vehicle_id = self._ensure_vehicle_context_id()
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "vehicle_context",
                "settings",
                "journey_management",
                "trip_management",
                "route_management",
                "pause_management",
                "charge_management",
                "costs_management",
                "vehicle_data_management",
                "export",
                "user_places",
                "user_charging_sites",
                "charging_site_database",
            ],
            description_placeholders={
                "vehicle_name": self._context_vehicle_name(),
                "vehicle_id": str(vehicle_id),
            },
        )

    async def async_step_vehicle_context(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select the vehicle used by vehicle-specific manual actions."""

        errors: dict[str, str] = {}
        options = self._vehicle_context_options()
        current_id = self._ensure_vehicle_context_id()

        if user_input is not None:
            try:
                selected_id = int(user_input.get(CONF_VEHICLE_CONTEXT))
                set_selected_vehicle_id(self.hass, selected_id)
            except (TypeError, ValueError):
                errors["base"] = "vehicle_context_invalid"
            else:
                self._vehicle_context_id = selected_id
                self._reset_vehicle_context_state()
                return await self.async_step_init()

        valid_values = {str(option["value"]) for option in options}
        default_value = str(current_id)
        if default_value not in valid_values:
            default_value = str(options[0]["value"])

        return self.async_show_form(
            step_id="vehicle_context",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_VEHICLE_CONTEXT,
                        default=default_value,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={
                "vehicle_name": self._context_vehicle_name(),
                "vehicle_id": str(current_id),
            },
        )


    async def _async_get_ui_translations(self) -> dict[str, str]:
        """Load shared Ford Triplog UI translations once."""

        if self._ui_translations is not None:
            return self._ui_translations

        translations = await async_get_translations(
            self.hass,
            self.hass.config.language,
            "common",
            {DOMAIN},
        )

        defaults = {
            "receipt": "Receipt",
            "receipt_none": "No receipt available",
            "receipt_status_not_started": "Not started",
            "receipt_status_queued": "Queued",
            "receipt_status_running": "Running",
            "receipt_status_completed": "Completed",
            "receipt_status_failed": "Failed",
            "receipt_status_unread": "Not read yet",
            "receipt_status_values_applied": "Values applied",
            "receipt_status_values_detected": "Values detected",
            "receipt_status_no_profile": "OCR completed · no profile",
            "receipt_status_ocr_completed": "OCR completed",
            "receipt_parser_none": "No parser values available",
            "receipt_parser_provider": "Provider",
            "receipt_parser_location": "Charging location",
            "receipt_parser_energy": "Energy",
            "receipt_parser_duration": "Duration",
            "receipt_parser_current": "Current",
            "receipt_parser_voltage": "Voltage",
            "receipt_parser_power": "Power",
            "receipt_parser_temperature": "Temperature",
            "receipt_parser_price": "Price per kWh",
            "receipt_parser_total": "Total",
            "receipt_profile_none": "No matching profile",
            "receipt_text_none": "No text detected.",
            "receipt_not_evaluated": "Not evaluated yet",
            "receipt_open_browser": "Open receipt in browser",
            "receipt_back_list": "Back to receipt list",
            "receipt_delete": "Delete receipt",
            "receipt_upload_ocr_enabled": (
                "enabled – receipt will be analysed automatically"
            ),
            "receipt_upload_ocr_disabled": (
                "disabled – receipt will only be stored"
            ),
            "ocr_enabled": "enabled",
            "ocr_disabled": "disabled",
            "ocr_service_disabled": "OCR disabled",
            "ocr_pdf_first_page": "First page only",
            "ocr_pdf_all_pages": "All pages / not specified",
            "operation_completed": "Operation completed",
            "charge": "Charging session",
            "unknown_charging_location": "Unknown charging location",
            "selection_back": "← Back",
            "selection_back_de": "← Back",
            "selection_back_pl": "← Back",
            "document_pdf": "PDF document",
            "document_image": "Image file",
            "document_generic": "Document",
            "profile": "Profile",
            "receipt_more": "more",
            "export_all_data": "all data",
            "export_from": "from {date}",
            "export_until": "until {date}",
            "export_range": "{start} to {end}",
        }

        self._ui_translations = {
            key: translations.get(
                f"component.{DOMAIN}.common.{key}",
                default,
            )
            for key, default in defaults.items()
        }
        return self._ui_translations

    async def _async_get_charge_translations(self) -> dict[str, str]:
        """Load Charge Manager translations once for this options flow."""

        if self._charge_translations is not None:
            return self._charge_translations

        translations = await async_get_translations(
            self.hass,
            self.hass.config.language,
            "common",
            {DOMAIN},
        )

        self._charge_translations = {
            "save": translations.get(
                f"component.{DOMAIN}.common.charge_action_save",
                "Save",
            ),
            "clear": translations.get(
                f"component.{DOMAIN}.common.charge_action_clear",
                "Clear costs",
            ),
            "add_receipt": translations.get(
                f"component.{DOMAIN}.common.charge_action_add_receipt",
                "Add receipt",
            ),
        }

        return self._charge_translations

    def _get_charge_manager(self):
        """Return the Charge Manager for this config entry."""

        runtime_data = self._get_context_runtime_data()

        manager = runtime_data.get("charge_manager")

        if manager is None:
            raise HomeAssistantError(
                "Charge Manager is not initialized"
            )

        return manager

    async def async_step_charge_management(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show charging-session navigation."""

        return self.async_show_menu(
            step_id="charge_management",
            menu_options=[
                "charge_selection",
                "charge_delete_selection",
                "init",
            ],
        )

    async def async_step_charge_delete_selection(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select one clearly suspicious charging session for deletion."""

        errors: dict[str, str] = {}

        try:
            charges = (
                await self._get_charge_manager()
                .async_get_suspicious_charges()
            )
        except (HomeAssistantError, OSError, ValueError):
            charges = []
            errors["base"] = "charge_load_failed"

        if user_input is not None:
            selected = str(
                user_input.get(CONF_CHARGE_DELETE_SELECTION) or ""
            ).strip()

            if selected == SELECTION_BACK:
                return await self.async_step_charge_management()

            if selected and not errors:
                self._selected_charge_id = selected
                return await self.async_step_charge_delete_confirm()

        options = [
            selector.SelectOptionDict(
                value=SELECTION_BACK,
                label=await self._selection_back_label(),
            ),
            *[
                selector.SelectOptionDict(
                    value=str(charge.charge_id),
                    label=await self._format_suspicious_charge_label(charge),
                )
                for charge in charges
                if charge.charge_id
            ],
        ]

        return self.async_show_form(
            step_id="charge_delete_selection",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CHARGE_DELETE_SELECTION,
                        default=options[0]["value"],
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={
                "charge_count": str(len(charges)),
            },
        )

    async def async_step_charge_delete_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Confirm deletion of one suspicious charging session."""

        if not self._selected_charge_id:
            return await self.async_step_charge_delete_selection()

        manager = self._get_charge_manager()
        charge = await manager.async_get_charge(self._selected_charge_id)

        if charge is None:
            self._selected_charge_id = None
            return self.async_show_form(
                step_id="charge_delete_confirm",
                data_schema=vol.Schema({}),
                errors={"base": "charge_not_found"},
            )

        if not manager.is_suspicious_charge(charge):
            self._selected_charge_id = None
            return self.async_show_form(
                step_id="charge_delete_confirm",
                data_schema=vol.Schema({}),
                errors={"base": "charge_not_suspicious"},
            )

        errors: dict[str, str] = {}

        if user_input is not None:
            if bool(user_input.get(CONF_CHARGE_DELETE_CONFIRM, False)):
                result = await manager.async_delete_charge(
                    self._selected_charge_id
                )
                if result.updated:
                    self._charge_result = {
                        "charge_id": str(result.charge_id),
                        "date": self._format_charge_datetime(
                            getattr(charge, "start_time", None)
                        ),
                        "location": await self._charge_location(charge),
                    }
                    self._selected_charge_id = None
                    return await self.async_step_charge_delete_result()

                errors["base"] = (
                    "charge_not_suspicious"
                    if result.reason == "charge_not_suspicious"
                    else "charge_delete_failed"
                )
            else:
                return await self.async_step_charge_delete_selection()

        duration = manager._charge_duration_seconds(charge)
        duration_text = (
            f"{duration} s"
            if duration is not None and duration < 120
            else (
                f"{round(duration / 60)} min"
                if duration is not None
                else "—"
            )
        )

        return self.async_show_form(
            step_id="charge_delete_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CHARGE_DELETE_CONFIRM,
                        default=False,
                    ): selector.BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders={
                "charge_id": str(charge.charge_id or ""),
                "date": self._format_charge_datetime(charge.start_time),
                "location": await self._charge_location(charge),
                "energy": self._format_optional_number(
                    getattr(charge, "energy_added_kwh", None),
                    3,
                ),
                "soc_start": self._format_optional_number(
                    getattr(charge, "soc_start", None),
                    0,
                ),
                "soc_end": self._format_optional_number(
                    getattr(charge, "soc_end", None),
                    0,
                ),
                "duration": duration_text,
                "cost_total": self._format_optional_number(
                    getattr(charge, "cost_total", None),
                    2,
                ),
                "currency": str(
                    getattr(charge, "currency", None) or "CHF"
                ),
            },
        )

    async def async_step_charge_delete_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show result after deleting one suspicious charging session."""

        if user_input is not None:
            return await self.async_step_charge_delete_selection()

        return self.async_show_form(
            step_id="charge_delete_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._charge_result,
        )

    async def async_step_charge_selection(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select one archived charging session."""

        errors: dict[str, str] = {}

        try:
            charges = await self._get_charge_manager().async_get_charges()
        except (HomeAssistantError, OSError, ValueError):
            charges = []
            errors["base"] = "charge_load_failed"

        if user_input is not None:
            selected_charge = str(
                user_input.get(CONF_CHARGE_SELECTION) or ""
            ).strip()
            if selected_charge == SELECTION_BACK:
                return await self.async_step_charge_management()

            if not errors and selected_charge:
                self._selected_charge_id = selected_charge
                return await self.async_step_charge_detail()

        options = [
            selector.SelectOptionDict(
                value=SELECTION_BACK,
                label=await self._selection_back_label(),
            ),
            *[
                selector.SelectOptionDict(
                    value=str(charge.charge_id),
                    label=await self._format_charge_label(charge),
                )
                for charge in charges
                if charge.charge_id
            ],
        ]

        schema: dict[Any, Any] = {}

        if options:
            schema[
                vol.Required(
                    CONF_CHARGE_SELECTION,
                    default=options[0]["value"],
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    mode=selector.SelectSelectorMode.LIST,
                )
            )

        return self.async_show_form(
            step_id="charge_selection",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={
                "charge_count": str(max(0, len(options) - 1)),
            },
        )

    async def async_step_charge_detail(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the selected charging session as a compact navigation hub."""

        if not self._selected_charge_id:
            return await self.async_step_charge_selection()

        charge = await self._get_charge_manager().async_get_charge(
            self._selected_charge_id
        )
        if charge is None:
            self._selected_charge_id = None
            return self.async_show_form(
                step_id="charge_detail",
                data_schema=vol.Schema({}),
                errors={"base": "charge_not_found"},
            )

        all_receipts = await self._get_receipt_storage().async_list()
        receipts = [
            receipt
            for receipt in all_receipts
            if str(receipt.get("target_type") or "")
            == RECEIPT_TARGET_CHARGE
            and str(receipt.get("target_id") or "")
            == self._selected_charge_id
        ]

        receipt_count = len(receipts)
        completed_count = sum(
            1
            for receipt in receipts
            if str(receipt.get("ocr_status") or "") == "completed"
        )
        applied_count = sum(
            1
            for receipt in receipts
            if bool(receipt.get("parser_confirmed", False))
        )

        self._charge_detail_placeholders = {
            "date": self._format_charge_datetime(charge.start_time),
            "location": await self._charge_location(charge),
            "energy": self._format_optional_number(
                getattr(charge, "energy_billed_kwh", None),
                3,
            ),
            "cost_total": self._format_optional_number(
                getattr(charge, "cost_total", None),
                2,
            ),
            "currency": str(getattr(charge, "currency", None) or "CHF"),
            "receipt_count": str(receipt_count),
            "completed_count": str(completed_count),
            "applied_count": str(applied_count),
        }

        return self.async_show_menu(
            step_id="charge_detail",
            menu_options=[
                "charge_technical",
                "charge_cost_edit",
                "charge_receipts",
                "charge_selection",
            ],
            description_placeholders=self._charge_detail_placeholders,
        )

    async def async_step_charge_technical(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show read-only technical charging-session details."""

        if not self._selected_charge_id:
            return await self.async_step_charge_selection()

        charge = await self._get_charge_manager().async_get_charge(
            self._selected_charge_id
        )
        if charge is None:
            return self.async_show_form(
                step_id="charge_technical",
                data_schema=vol.Schema({}),
                errors={"base": "charge_not_found"},
            )

        if user_input is not None:
            return await self.async_step_charge_detail()

        placeholders = {
            "charge_id": str(charge.charge_id or ""),
            "start": self._format_charge_datetime(charge.start_time),
            "end": self._format_charge_datetime(charge.end_time),
            "location": await self._charge_location(charge),
            "soc_start": self._format_optional_number(
                getattr(charge, "soc_start", None),
                0,
            ),
            "soc_end": self._format_optional_number(
                getattr(charge, "soc_end", None),
                0,
            ),
            "energy": self._format_optional_number(
                getattr(charge, "energy_kwh", None),
                3,
            ),
            "energy_billed": self._format_optional_number(
                getattr(charge, "energy_billed_kwh", None),
                3,
            ),
        }

        return self.async_show_form(
            step_id="charge_technical",
            data_schema=vol.Schema({}),
            description_placeholders=placeholders,
        )

    async def async_step_charge_receipts(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show receipt actions for the selected charging session."""

        if not self._selected_charge_id:
            return await self.async_step_charge_selection()

        if user_input is not None:
            return await self.async_step_charge_detail()

        all_receipts = await self._get_receipt_storage().async_list()
        receipts = [
            receipt
            for receipt in all_receipts
            if str(receipt.get("target_type") or "")
            == RECEIPT_TARGET_CHARGE
            and str(receipt.get("target_id") or "")
            == self._selected_charge_id
        ]

        ui_text = await self._async_get_ui_translations()

        if receipts:
            lines = []
            for receipt in receipts[:10]:
                filename = str(
                    receipt.get("original_filename")
                    or receipt.get("filename")
                    or ui_text["receipt"]
                )
                lines.append(
                    f"{filename} · "
                    f"{self._format_receipt_processing_status(receipt, ui_text)}"
                )
            receipt_summary = "\n".join(lines)
            if len(receipts) > 10:
                receipt_summary += (
                    f"\n… +{len(receipts) - 10} "
                    f"{ui_text['receipt_more']}"
                )
        else:
            receipt_summary = ui_text["receipt_none"]

        return self.async_show_menu(
            step_id="charge_receipts",
            menu_options=[
                "charge_receipt_upload",
                "charge_receipt_list",
                "charge_detail",
            ],
            description_placeholders={
                "receipt_count": str(len(receipts)),
                "receipt_summary": receipt_summary,
                "ocr_status": (
                    ui_text["ocr_enabled"]
                    if bool(self._options.get(CONF_OCR_ENABLED, False))
                    else ui_text["ocr_disabled"]
                ),
            },
        )

    async def async_step_charge_cost_edit(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Edit manual costs for the selected charging session."""

        if not self._selected_charge_id:
            return await self.async_step_charge_selection()

        manager = self._get_charge_manager()
        charge_text = await self._async_get_charge_translations()
        charge = await manager.async_get_charge(
            self._selected_charge_id
        )

        if charge is None:
            self._selected_charge_id = None
            return self.async_show_form(
                step_id="charge_cost_edit",
                data_schema=vol.Schema({}),
                errors={"base": "charge_not_found"},
            )

        errors: dict[str, str] = {}

        if user_input is not None:
            action = str(
                user_input.get(
                    CONF_CHARGE_ACTION,
                    CHARGE_ACTION_SAVE,
                )
            )

            try:
                if action == CHARGE_ACTION_CLEAR:
                    result = await manager.async_clear_cost(
                        self._selected_charge_id
                    )
                else:
                    # The form shows rounded values and represents missing
                    # optional amounts as 0. Treat these as unchanged, so an
                    # OK click confirms the existing home tariff / OCR values
                    # without converting them to manual or writing 0 kWh.
                    cost_fields = (
                        (CONF_CHARGE_ENERGY_BILLED_KWH, "energy_billed_kwh"),
                        (CONF_CHARGE_ENERGY_COST, "energy_cost"),
                        (CONF_CHARGE_SESSION_FEE, "session_fee"),
                        (CONF_CHARGE_TIME_FEE, "time_fee"),
                        (CONF_CHARGE_BLOCKING_FEE, "blocking_fee"),
                        (CONF_CHARGE_PARKING_FEE, "parking_fee"),
                        (CONF_CHARGE_OTHER_COST, "other_cost"),
                    )
                    unchanged = (
                        str(user_input[CONF_CHARGE_CURRENCY]).upper()
                        == str(charge.currency or "CHF").upper()
                    )
                    for field, attr in cost_fields:
                        if field not in user_input:
                            continue
                        supplied = user_input[field]
                        original = getattr(charge, attr, None)
                        if abs(float(supplied or 0) - float(original or 0)) > 0.011:
                            unchanged = False
                            break
                    if unchanged:
                        result = await manager.async_confirm_cost(
                            self._selected_charge_id
                        )
                    else:
                        result = await manager.async_set_cost(
                            self._selected_charge_id,
                            currency=user_input[
                                CONF_CHARGE_CURRENCY
                            ],
                            cost_total=None,
                            energy_billed_kwh=user_input.get(
                                CONF_CHARGE_ENERGY_BILLED_KWH
                            ),
                            energy_cost=user_input.get(
                                CONF_CHARGE_ENERGY_COST
                            ),
                            session_fee=user_input.get(
                                CONF_CHARGE_SESSION_FEE
                            ),
                            time_fee=user_input.get(
                                CONF_CHARGE_TIME_FEE
                            ),
                            blocking_fee=user_input.get(
                                CONF_CHARGE_BLOCKING_FEE
                            ),
                            parking_fee=user_input.get(
                                CONF_CHARGE_PARKING_FEE
                            ),
                            other_cost=user_input.get(
                                CONF_CHARGE_OTHER_COST
                            ),
                            energy_billed_source="manual",
                        )
            except (HomeAssistantError, ValueError):
                errors["base"] = "charge_cost_save_failed"
            else:
                if not result.updated:
                    errors["base"] = (
                        "charge_not_found"
                        if result.reason == "charge_not_found"
                        else "charge_cost_save_failed"
                    )
                else:
                    saved_charge = result.charge
                    self._charge_result = {
                        "charge_id": result.charge_id,
                        "action": result.action,
                        "cost_total": self._format_optional_number(
                            getattr(saved_charge, "cost_total", None),
                            2,
                        ),
                        "currency": str(
                            getattr(saved_charge, "currency", None) or "—"
                        ),
                        "price_per_kwh": self._format_optional_number(
                            getattr(
                                saved_charge,
                                "effective_price_per_kwh",
                                getattr(
                                    saved_charge,
                                    "price_per_kwh",
                                    None,
                                ),
                            ),
                            4,
                        ),
                        "energy_price_per_kwh": self._format_optional_number(
                            getattr(
                                saved_charge,
                                "energy_price_per_kwh",
                                None,
                            ),
                            4,
                        ),
                        "energy_billed_kwh": self._format_optional_number(
                            getattr(
                                saved_charge,
                                "energy_billed_kwh",
                                None,
                            ),
                            2,
                        ),
                        "charging_loss_kwh": self._format_optional_number(
                            getattr(
                                saved_charge,
                                "charging_loss_kwh",
                                None,
                            ),
                            2,
                        ),
                        "charging_loss_percent": self._format_optional_number(
                            getattr(
                                saved_charge,
                                "charging_loss_percent",
                                None,
                            ),
                            2,
                        ),
                    }
                    return await self.async_step_charge_cost_result()

        default_currency = str(charge.currency or "CHF").upper()
        default_energy_billed = (
            float(charge.energy_billed_kwh)
            if getattr(charge, "energy_billed_kwh", None) is not None
            else 0.0
        )

        return self.async_show_form(
            step_id="charge_cost_edit",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_CHARGE_ENERGY_BILLED_KWH,
                        default=default_energy_billed,
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=1000,
                            step=0.01,
                            unit_of_measurement="kWh",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_CHARGE_ENERGY_COST,
                        default=float(
                            getattr(charge, "energy_cost", None) or 0.0
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=100000,
                            step=0.01,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_CHARGE_SESSION_FEE,
                        default=float(
                            getattr(charge, "session_fee", None) or 0.0
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=100000,
                            step=0.01,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_CHARGE_TIME_FEE,
                        default=float(
                            getattr(charge, "time_fee", None) or 0.0
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=100000,
                            step=0.01,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_CHARGE_BLOCKING_FEE,
                        default=float(
                            getattr(charge, "blocking_fee", None) or 0.0
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=100000,
                            step=0.01,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_CHARGE_PARKING_FEE,
                        default=float(
                            getattr(charge, "parking_fee", None) or 0.0
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=100000,
                            step=0.01,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_CHARGE_OTHER_COST,
                        default=float(
                            getattr(charge, "other_cost", None) or 0.0
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=100000,
                            step=0.01,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_CHARGE_CURRENCY,
                        default=default_currency,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                "CHF",
                                "EUR",
                                "GBP",
                                "USD",
                            ],
                            custom_value=True,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Required(
                        CONF_CHARGE_ACTION,
                        default=CHARGE_ACTION_SAVE,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=CHARGE_ACTION_SAVE,
                                    label=charge_text["save"],
                                ),
                                selector.SelectOptionDict(
                                    value=CHARGE_ACTION_CLEAR,
                                    label=charge_text["clear"],
                                ),
                                selector.SelectOptionDict(
                                    value=CHARGE_ACTION_ADD_RECEIPT,
                                    label=charge_text["add_receipt"],
                                ),
                            ],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
            errors=errors,
            description_placeholders={
                "charge_id": str(charge.charge_id or ""),
                "date": self._format_charge_datetime(
                    charge.start_time
                ),
                "location": await self._charge_location(charge),
                "energy_kwh": self._format_optional_number(
                    charge.energy_added_kwh,
                    2,
                ),
                "start_soc": self._format_optional_number(
                    charge.start_soc,
                    1,
                ),
                "end_soc": self._format_optional_number(
                    charge.end_soc,
                    1,
                ),
                "current_cost": self._format_optional_number(
                    charge.cost_total,
                    2,
                ),
                "current_currency": str(
                    charge.currency or "—"
                ),
                "current_price_per_kwh": (
                    self._format_optional_number(
                        getattr(
                            charge,
                            "effective_price_per_kwh",
                            charge.price_per_kwh,
                        ),
                        4,
                    )
                ),
                "current_energy_price_per_kwh": (
                    self._format_optional_number(
                        getattr(
                            charge,
                            "energy_price_per_kwh",
                            None,
                        ),
                        4,
                    )
                ),
                "current_energy_billed_kwh": (
                    self._format_optional_number(
                        getattr(
                            charge,
                            "energy_billed_kwh",
                            None,
                        ),
                        2,
                    )
                ),
                "current_charging_loss_kwh": (
                    self._format_optional_number(
                        getattr(
                            charge,
                            "charging_loss_kwh",
                            None,
                        ),
                        2,
                    )
                ),
                "current_charging_loss_percent": (
                    self._format_optional_number(
                        getattr(
                            charge,
                            "charging_loss_percent",
                            None,
                        ),
                        2,
                    )
                ),
            },
        )

    async def async_step_charge_receipt_list(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show only receipts assigned to the selected charging session."""

        if not self._selected_charge_id:
            return await self.async_step_charge_selection()

        errors: dict[str, str] = {}

        try:
            all_receipts = await self._get_receipt_storage().async_list()
        except (HomeAssistantError, OSError, RuntimeError, ValueError):
            _LOGGER.exception(
                "Unable to load receipts for charge: charge_id=%s",
                self._selected_charge_id,
            )
            all_receipts = []
            errors["base"] = "receipt_load_failed"

        receipts = [
            receipt
            for receipt in all_receipts
            if str(receipt.get("target_type") or "")
            == RECEIPT_TARGET_CHARGE
            and str(receipt.get("target_id") or "")
            == self._selected_charge_id
        ]

        options = [
            selector.SelectOptionDict(
                value=str(receipt.get("receipt_id")),
                label=(
                    f"{self._format_receipt_processing_status(receipt, await self._async_get_ui_translations())} · "
                    f"{receipt.get('original_filename') or receipt.get('filename') or receipt.get('receipt_id')}"
                ),
            )
            for receipt in receipts
            if receipt.get("receipt_id")
        ]

        options.insert(
            0,
            selector.SelectOptionDict(
                value=SELECTION_BACK,
                label=await self._selection_back_label(),
            ),
        )

        if user_input is not None:
            selected_receipt = str(
                user_input.get(CONF_RECEIPT_LIST_SELECTION) or ""
            )
            if selected_receipt == SELECTION_BACK:
                return await self.async_step_charge_receipts()

            if not errors and selected_receipt:
                self._selected_receipt_id = selected_receipt
                return await self.async_step_charge_receipt_detail()

        schema: dict[Any, Any] = {}
        if options:
            schema[
                vol.Required(
                    CONF_RECEIPT_LIST_SELECTION,
                    default=options[0]["value"],
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        return self.async_show_form(
            step_id="charge_receipt_list",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={
                "charge_id": self._selected_charge_id,
                "receipt_count": str(len(receipts)),
            },
        )

    async def async_step_charge_receipt_detail(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show actions for one receipt of the selected charging session."""

        if not self._selected_charge_id:
            return await self.async_step_charge_selection()
        if not self._selected_receipt_id:
            return await self.async_step_charge_receipt_list()

        receipt = await self._get_receipt_storage().async_get(
            self._selected_receipt_id
        )
        if receipt is None:
            self._selected_receipt_id = None
            return self.async_show_form(
                step_id="charge_receipt_detail",
                data_schema=vol.Schema({}),
                errors={"base": "receipt_not_found"},
            )

        if (
            str(receipt.get("target_type") or "") != RECEIPT_TARGET_CHARGE
            or str(receipt.get("target_id") or "")
            != self._selected_charge_id
        ):
            self._selected_receipt_id = None
            return self.async_show_form(
                step_id="charge_receipt_detail",
                data_schema=vol.Schema({}),
                errors={"base": "receipt_not_charge"},
            )

        ui_text = await self._async_get_ui_translations()

        parser_result = receipt.get("parser_result", {})
        if not isinstance(parser_result, dict):
            parser_result = {}

        fields = parser_result.get("fields", {})
        if not isinstance(fields, dict):
            fields = {}

        ocr_status = str(
            receipt.get("ocr_status") or "not_started"
        ).lower()
        ocr_status_text = {
            "completed": ui_text["receipt_status_completed"],
            "running": ui_text["receipt_status_running"],
            "failed": ui_text["receipt_status_failed"],
            "not_started": ui_text["receipt_status_not_started"],
        }.get(ocr_status, ocr_status)

        detail_lines: list[str] = []

        provider = (
            fields.get("merchant")
            or fields.get("provider")
        )
        if provider:
            detail_lines.append(f"{ui_text['receipt_parser_provider']}: {provider}")

        station = fields.get("station")
        if station:
            detail_lines.append(f"{ui_text['receipt_parser_location']}: {station}")

        energy = fields.get("energy_kwh")
        if isinstance(energy, (int, float)):
            detail_lines.append(f"{ui_text['receipt_parser_energy']}: {float(energy):.3f} kWh")

        duration_seconds = fields.get("duration_seconds")
        if isinstance(duration_seconds, (int, float)):
            total_seconds = int(duration_seconds)
            hours, remainder = divmod(total_seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            detail_lines.append(
                f"{ui_text['receipt_parser_duration']}: {hours:02d}:{minutes:02d}:{seconds:02d}"
            )

        current_a = fields.get("current_limit_a")
        if isinstance(current_a, (int, float)):
            detail_lines.append(f"{ui_text['receipt_parser_current']}: {float(current_a):g} A")

        voltage_v = fields.get("voltage_v")
        if isinstance(voltage_v, (int, float)):
            detail_lines.append(f"{ui_text['receipt_parser_voltage']}: {float(voltage_v):g} V")

        power_kw = fields.get("power_kw")
        if isinstance(power_kw, (int, float)):
            detail_lines.append(f"{ui_text['receipt_parser_power']}: {float(power_kw):g} kW")

        temperature_c = fields.get("temperature_c")
        if isinstance(temperature_c, (int, float)):
            detail_lines.append(
                f"{ui_text['receipt_parser_temperature']}: {float(temperature_c):g} °C"
            )

        price_per_kwh = fields.get("price_per_kwh")
        currency = str(fields.get("currency") or "CHF")
        if isinstance(price_per_kwh, (int, float)):
            detail_lines.append(
                f"{ui_text['receipt_parser_price']}: {float(price_per_kwh):.3f} {currency}"
            )

        total = (
            fields.get("amount_payable")
            if fields.get("amount_payable") is not None
            else fields.get("total")
        )
        if isinstance(total, (int, float)):
            detail_lines.append(
                f"{ui_text['receipt_parser_total']}: {float(total):.2f} {currency}"
            )

        if not detail_lines:
            detail_lines.append(ui_text["receipt_parser_none"])

        placeholders = {
            "filename": str(
                receipt.get("original_filename")
                or receipt.get("filename")
                or ui_text["receipt"]
            ),
            "status": self._format_receipt_processing_status(receipt, ui_text),
            "ocr_status": ocr_status_text,
            "profile": str(
                parser_result.get("profile_name")
                or ui_text["receipt_profile_none"]
            ),
            "details": "\n".join(detail_lines),
        }

        menu_options = ["charge_receipt_open"]
        if bool(self._options.get(CONF_OCR_ENABLED, False)):
            menu_options.append("charge_receipt_ocr")
        if str(receipt.get("parse_status") or "") == "parsed":
            menu_options.append("charge_receipt_apply")
        if (
            str(receipt.get("ocr_status") or "") == "completed"
            and str(receipt.get("parse_status") or "") != "parsed"
        ):
            menu_options.append("charge_receipt_parser_create")
        menu_options.extend(
            [
                "charge_receipt_delete",
                "charge_receipt_list",
            ]
        )

        return self.async_show_menu(
            step_id="charge_receipt_detail",
            menu_options=menu_options,
            description_placeholders=placeholders,
        )

    async def async_step_charge_receipt_apply(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Review and apply parser values for the selected charge receipt."""

        if not self._selected_receipt_id:
            return await self.async_step_charge_receipt_list()

        self._selected_apply_receipt_id = self._selected_receipt_id
        return await self.async_step_receipt_apply_edit()

    async def async_step_charge_receipt_open(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Open the signed receipt URL using a Home Assistant external step."""

        if not self._selected_receipt_id:
            return await self.async_step_charge_receipt_list()

        receipt_path = (
            f"/api/ford_triplog/receipts/{self._selected_receipt_id}"
        )
        signed_path = async_sign_path(
            self.hass,
            receipt_path,
            timedelta(minutes=10),
            use_content_user=True,
        )

        try:
            base_url = get_url(
                self.hass,
                allow_internal=True,
                allow_external=True,
                allow_cloud=True,
                allow_ip=True,
                prefer_external=True,
            ).rstrip("/")
            receipt_url = f"{base_url}{signed_path}"
        except NoURLAvailableError:
            receipt_url = signed_path

        return self.async_external_step(
            step_id="charge_receipt_open",
            url=receipt_url,
        )

    async def async_step_charge_receipt_ocr(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Run OCR again for the selected charge receipt."""

        if not self._selected_receipt_id:
            return await self.async_step_charge_receipt_list()

        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                receipt = await self._get_receipt_storage().async_analyze(
                    self._selected_receipt_id,
                    self._get_ocr_client(),
                )
            except FordTriplogOCRAuthenticationError:
                _LOGGER.exception(
                    "Charge receipt OCR authentication failed: receipt_id=%s",
                    self._selected_receipt_id,
                )
                errors["base"] = "ocr_authentication_failed"
            except FordTriplogOCRConnectionError:
                _LOGGER.exception(
                    "Charge receipt OCR connection failed: receipt_id=%s",
                    self._selected_receipt_id,
                )
                errors["base"] = "ocr_connection_failed"
            except FordTriplogOCRResponseError:
                _LOGGER.exception(
                    "Charge receipt OCR response failed: receipt_id=%s",
                    self._selected_receipt_id,
                )
                errors["base"] = "receipt_ocr_response_failed"
            except Exception:
                _LOGGER.exception(
                    "Charge receipt OCR failed: receipt_id=%s",
                    self._selected_receipt_id,
                )
                errors["base"] = "receipt_ocr_failed"
            else:
                return await self.async_step_charge_receipt_detail()

        return self.async_show_form(
            step_id="charge_receipt_ocr",
            data_schema=vol.Schema({}),
            errors=errors,
        )

    async def async_step_charge_receipt_parser_create(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Create a basic user parser profile from the selected OCR receipt."""

        if not self._selected_receipt_id:
            return await self.async_step_charge_receipt_list()

        receipt = await self._get_receipt_storage().async_get(
            self._selected_receipt_id
        )
        if receipt is None:
            return await self.async_step_charge_receipt_list()

        ocr_result = receipt.get("ocr_result", {})
        if not isinstance(ocr_result, dict):
            ocr_result = {}
        raw_text = str(ocr_result.get("raw_text") or "").strip()

        if not raw_text:
            return self.async_show_form(
                step_id="charge_receipt_parser_create",
                data_schema=vol.Schema({}),
                errors={"base": "receipt_no_ocr_text"},
            )

        lines = [
            line.strip()
            for line in raw_text.splitlines()
            if line.strip()
        ]
        suggested_match = next(
            (
                line
                for line in lines
                if len(line) >= 4
                and not re.fullmatch(r"[\d.,:%°A-Za-z+-]+", line)
            ),
            lines[0] if lines else "",
        )
        if "EV Charger" in raw_text:
            suggested_match = "EV Charger"

        errors: dict[str, str] = {}

        if user_input is not None:
            name = str(
                user_input.get(CONF_USER_PARSER_NAME) or ""
            ).strip()
            match_text = str(
                user_input.get(CONF_USER_PARSER_MATCH_TEXT) or ""
            ).strip()
            provider = str(
                user_input.get(CONF_USER_PARSER_PROVIDER) or ""
            ).strip()
            location = str(
                user_input.get(CONF_USER_PARSER_LOCATION) or ""
            ).strip()

            if not name or not match_text:
                errors["base"] = "user_parser_required_fields"
            elif match_text.casefold() not in raw_text.casefold():
                errors["base"] = "user_parser_match_not_found"
            else:
                profile_id = (
                    "user_"
                    + re.sub(
                        r"[^a-z0-9]+",
                        "_",
                        name.casefold(),
                    ).strip("_")
                )
                fields: dict[str, Any] = {}

                if provider:
                    fields["provider"] = {
                        "method": "fixed",
                        "value": provider,
                    }
                    fields["merchant"] = {
                        "method": "fixed",
                        "value": provider,
                    }
                if location:
                    fields["station"] = {
                        "method": "fixed",
                        "value": location,
                    }

                if bool(user_input.get(CONF_USER_PARSER_ENERGY, True)):
                    fields["energy_kwh"] = {
                        "patterns": [
                            r"([\d.,]+)\s*kWh\b"
                        ],
                        "transform": "decimal",
                        "required": True,
                    }
                if bool(user_input.get(CONF_USER_PARSER_DURATION, True)):
                    fields["duration_seconds"] = {
                        "patterns": [
                            r"\b(\d{1,2}:\d{2}:\d{2})\b"
                        ],
                        "transform": "duration_hhmmss",
                    }
                if bool(user_input.get(CONF_USER_PARSER_CURRENT, True)):
                    fields["current_limit_a"] = {
                        "patterns": [
                            r"\b([\d.,]+)\s*A\b"
                        ],
                        "transform": "decimal",
                    }
                if bool(user_input.get(CONF_USER_PARSER_VOLTAGE, True)):
                    fields["voltage_v"] = {
                        "patterns": [
                            r"(?:C:\s*)?([\d.,]+)\s*V\b"
                        ],
                        "transform": "decimal",
                    }
                if bool(user_input.get(CONF_USER_PARSER_POWER, True)):
                    fields["power_kw"] = {
                        "patterns": [
                            r"\b([\d.,]+)\s*kW\b"
                        ],
                        "transform": "decimal",
                    }
                if bool(user_input.get(CONF_USER_PARSER_TEMPERATURE, True)):
                    fields["temperature_c"] = {
                        "patterns": [
                            r"\b([\d.,]+)\s*[°℃]\s*C?\b"
                        ],
                        "transform": "decimal",
                    }

                profile = {
                    "schema": 1,
                    "profile_id": profile_id,
                    "name": name,
                    "version": "1.0",
                    "country": str(self.hass.config.country or ""),
                    "status": "user",
                    "priority": 200,
                    "match_threshold": 1.0,
                    "match": {
                        "required_contains": [match_text],
                        "optional_contains": [],
                    },
                    "fields": fields,
                }

                try:
                    await self._get_receipt_storage().async_create_user_parser_profile(
                        profile
                    )
                    updated = await self._get_receipt_storage().async_reparse(
                        self._selected_receipt_id
                    )
                except Exception:
                    _LOGGER.exception(
                        "Unable to create user parser profile: "
                        "receipt_id=%s profile_id=%s",
                        self._selected_receipt_id,
                        profile_id,
                    )
                    errors["base"] = "user_parser_create_failed"
                else:
                    if str(updated.get("parse_status") or "") != "parsed":
                        errors["base"] = "user_parser_test_failed"
                    else:
                        return await self.async_step_charge_receipt_detail()

        return self.async_show_form(
            step_id="charge_receipt_parser_create",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_USER_PARSER_NAME,
                        default="Mobile Wallbox Zuhause",
                    ): selector.TextSelector(),
                    vol.Required(
                        CONF_USER_PARSER_MATCH_TEXT,
                        default=suggested_match,
                    ): selector.TextSelector(),
                    vol.Optional(
                        CONF_USER_PARSER_PROVIDER,
                        default="Mobile Wallbox",
                    ): selector.TextSelector(),
                    vol.Optional(
                        CONF_USER_PARSER_LOCATION,
                        default="Home",
                    ): selector.TextSelector(),
                    vol.Required(
                        CONF_USER_PARSER_ENERGY,
                        default=True,
                    ): selector.BooleanSelector(),
                    vol.Required(
                        CONF_USER_PARSER_DURATION,
                        default=True,
                    ): selector.BooleanSelector(),
                    vol.Required(
                        CONF_USER_PARSER_CURRENT,
                        default=True,
                    ): selector.BooleanSelector(),
                    vol.Required(
                        CONF_USER_PARSER_VOLTAGE,
                        default=True,
                    ): selector.BooleanSelector(),
                    vol.Required(
                        CONF_USER_PARSER_POWER,
                        default=True,
                    ): selector.BooleanSelector(),
                    vol.Required(
                        CONF_USER_PARSER_TEMPERATURE,
                        default=True,
                    ): selector.BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders={
                "filename": str(
                    receipt.get("original_filename")
                    or receipt.get("filename")
                    or (await self._async_get_ui_translations())["receipt"]
                ),
                "raw_text": raw_text[:2000],
            },
        )

    async def async_step_charge_receipt_delete(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Delete the selected charge receipt."""

        if not self._selected_receipt_id:
            return await self.async_step_charge_receipt_list()

        errors: dict[str, str] = {}

        receipt = await self._get_receipt_storage().async_get(
            self._selected_receipt_id
        )
        if receipt is None:
            self._selected_receipt_id = None
            return await self.async_step_charge_receipt_list()

        if user_input is not None:
            confirmed = bool(user_input.get("confirm", False))
            if not confirmed:
                return await self.async_step_charge_receipt_detail()

            try:
                deleted = await self._get_receipt_storage().async_remove(
                    self._selected_receipt_id
                )
            except Exception:
                _LOGGER.exception(
                    "Unable to delete charge receipt: receipt_id=%s",
                    self._selected_receipt_id,
                )
                errors["base"] = "receipt_delete_failed"
            else:
                if not deleted:
                    errors["base"] = "receipt_delete_failed"
                else:
                    self._selected_receipt_id = None
                    return await self.async_step_charge_receipt_list()

        return self.async_show_form(
            step_id="charge_receipt_delete",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "confirm",
                        default=False,
                    ): selector.BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders={
                "filename": str(
                    receipt.get("original_filename")
                    or receipt.get("filename")
                    or (await self._async_get_ui_translations())["receipt"]
                )
            },
        )

    async def async_step_charge_receipt_upload(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Attach a receipt to the currently selected charging session."""

        if not self._selected_charge_id:
            return await self.async_step_charge_selection()

        charge = await self._get_charge_manager().async_get_charge(
            self._selected_charge_id
        )
        if charge is None:
            missing_charge_id = str(self._selected_charge_id or "")
            self._selected_charge_id = None
            return self.async_show_form(
                step_id="charge_receipt_upload",
                data_schema=vol.Schema({}),
                errors={"base": "charge_not_found"},
                description_placeholders={
                    "charge_id": missing_charge_id,
                    "date": "—",
                    "location": "—",
                    "ocr_status": "—",
                },
            )

        errors: dict[str, str] = {}

        if user_input is not None:
            uploaded_file_id = user_input[CONF_RECEIPT_FILE]
            charge_id = self._selected_charge_id
            try:
                with process_uploaded_file(
                    self.hass,
                    uploaded_file_id,
                ) as uploaded_path:
                    receipt = await self._get_receipt_storage().async_import(
                        uploaded_path,
                        target_type=RECEIPT_TARGET_CHARGE,
                        target_id=charge_id,
                        original_name=uploaded_path.name,
                        note=str(user_input.get(CONF_RECEIPT_NOTE) or ""),
                    )
            except (HomeAssistantError, OSError, ValueError):
                _LOGGER.exception(
                    "Unable to attach receipt to charge: charge_id=%s",
                    charge_id,
                )
                errors["base"] = "receipt_import_failed"
            else:
                receipt_id = str(receipt.get("receipt_id") or "")
                filename = str(
                    receipt.get("original_filename")
                    or receipt.get("filename")
                    or (await self._async_get_ui_translations())["receipt"]
                )

                if not bool(self._options.get(CONF_OCR_ENABLED, False)):
                    self._selected_receipt_id = receipt_id
                    return await self.async_step_charge_receipt_detail()

                try:
                    analyzed = await self._get_receipt_storage().async_analyze(
                        receipt_id,
                        self._get_ocr_client(),
                    )
                except (
                    FordTriplogOCRAuthenticationError,
                    FordTriplogOCRConnectionError,
                    FordTriplogOCRResponseError,
                    HomeAssistantError,
                    OSError,
                    RuntimeError,
                    ValueError,
                ):
                    _LOGGER.exception(
                        "Automatic receipt OCR failed after upload: "
                        "receipt_id=%s charge_id=%s",
                        receipt_id,
                        charge_id,
                    )
                    self._selected_receipt_id = receipt_id
                    return await self.async_step_charge_receipt_detail()

                if str(analyzed.get("parse_status") or "") == "parsed":
                    self._selected_receipt_id = receipt_id
                    self._selected_apply_receipt_id = receipt_id
                    return await self.async_step_receipt_apply_edit()

                self._selected_receipt_id = receipt_id
                return await self.async_step_charge_receipt_detail()

        return self.async_show_form(
            step_id="charge_receipt_upload",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_RECEIPT_FILE): selector.FileSelector(
                        selector.FileSelectorConfig(
                            accept=(
                                ".pdf,.jpg,.jpeg,.png,.webp,"
                                "application/pdf,image/jpeg,image/png,image/webp"
                            )
                        )
                    ),
                    vol.Optional(
                        CONF_RECEIPT_NOTE,
                        default="",
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(multiline=True)
                    ),
                }
            ),
            errors=errors,
            description_placeholders={
                "charge_id": str(charge.charge_id or ""),
                "date": self._format_charge_datetime(charge.start_time),
                "location": await self._charge_location(charge),
                "ocr_status": (
                    (await self._async_get_ui_translations())[
                        "receipt_upload_ocr_enabled"
                    ]
                    if bool(self._options.get(CONF_OCR_ENABLED, False))
                    else (await self._async_get_ui_translations())[
                        "receipt_upload_ocr_disabled"
                    ]
                ),
            },
        )

    async def async_step_charge_cost_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the result of a charging-cost operation."""

        if user_input is not None:
            return await self.async_step_charge_detail()

        return self.async_show_form(
            step_id="charge_cost_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._charge_result,
        )

    async def _format_suspicious_charge_label(
        self,
        charge: Any,
    ) -> str:
        """Return compact label for one suspicious charging session."""

        parts = [
            self._format_charge_datetime(
                getattr(charge, "start_time", None)
            ),
            await self._charge_location(charge),
        ]

        energy = getattr(charge, "energy_added_kwh", None)
        try:
            energy_text = f"{float(energy):.2f} kWh"
        except (TypeError, ValueError):
            energy_text = "— kWh"
        parts.append(energy_text)

        soc_start = self._format_optional_number(
            getattr(charge, "start_soc", None),
            0,
        )
        soc_end = self._format_optional_number(
            getattr(charge, "end_soc", None),
            0,
        )
        parts.append(f"{soc_start} → {soc_end} %")

        return " · ".join(
            part for part in parts if part
        )

    async def _format_charge_label(self, charge: Any) -> str:
        """Return a short one-line label for a charging session."""

        date_text = self._format_charge_datetime(
            getattr(charge, "start_time", None)
        )
        location = await self._charge_location(charge)

        parts = [
            date_text,
            location,
        ]

        energy = getattr(charge, "energy_billed_kwh", None)
        if energy is None:
            energy = getattr(charge, "energy_added_kwh", None)
        try:
            energy_value = float(energy) if energy is not None else None
        except (TypeError, ValueError):
            energy_value = None

        if energy_value is not None and energy_value > 0:
            parts.append(f"{energy_value:.2f} kWh")

        cost_total = getattr(charge, "cost_total", None)
        currency = str(getattr(charge, "currency", None) or "").strip()

        if cost_total is not None:
            try:
                parts.append(f"{float(cost_total):.2f} {currency}".strip())
            except (TypeError, ValueError):
                pass

        return " · ".join(part for part in parts if part)

    @staticmethod
    def _format_charge_datetime(value: Any) -> str:
        """Return a compact Home Assistant local date and time."""

        if not value:
            return "—"

        try:
            timestamp = datetime.fromisoformat(
                str(value).replace("Z", "+00:00")
            )
        except (TypeError, ValueError):
            return str(value)

        if timestamp.tzinfo is None:
            timestamp = dt_util.as_local(
                timestamp.replace(tzinfo=dt_util.UTC)
            )
        else:
            timestamp = dt_util.as_local(timestamp)

        return timestamp.strftime("%d.%m.%Y %H:%M")

    async def _charge_location(self, charge: Any) -> str:
        """Return a short charging location label."""

        for attribute in (
            "charging_site_name",
            "charging_site_brand",
            "charging_site_operator",
            "charging_site_network",
        ):
            value = getattr(charge, attribute, None)
            if value:
                normalized = str(value).strip()
                if normalized:
                    return normalized

        address = getattr(charge, "start_address", None)

        if isinstance(address, dict):
            road = str(
                address.get("road")
                or address.get("street")
                or ""
            ).strip()
            house_number = str(
                address.get("house_number")
                or ""
            ).strip()
            city = str(
                address.get("city")
                or address.get("town")
                or address.get("village")
                or address.get("municipality")
                or ""
            ).strip()

            street_line = " ".join(
                part
                for part in (road, house_number)
                if part
            )

            compact = ", ".join(
                part
                for part in (street_line, city)
                if part
            )
            if compact:
                return compact

            for key in ("display", "display_name", "formatted"):
                value = address.get(key)
                if value:
                    return str(value).split(",", 1)[0].strip()

        if address:
            return str(address).split(",", 1)[0].strip()

        return (
            await self._async_get_ui_translations()
        )["unknown_charging_location"]

    @staticmethod
    def _format_optional_number(
        value: Any,
        digits: int,
    ) -> str:
        """Format an optional numeric value."""

        if value is None:
            return "—"

        try:
            return f"{float(value):.{digits}f}"
        except (TypeError, ValueError):
            return "—"



    async def _async_get_pause_translations(self) -> dict[str, str]:
        """Load Pause Editor translations once for this options flow."""

        if self._pause_translations is not None:
            return self._pause_translations

        translations = await async_get_translations(
            self.hass,
            self.hass.config.language,
            "common",
            {DOMAIN},
        )

        self._pause_translations = {
            "save": translations.get(
                f"component.{DOMAIN}.common.pause_action_save",
                "Save",
            ),
            "clear": translations.get(
                f"component.{DOMAIN}.common.pause_action_clear",
                "Clear",
            ),
            "back": translations.get(
                f"component.{DOMAIN}.common.pause_action_back",
                "Back to pauses",
            ),
        }

        return self._pause_translations

    def _get_journey_storage(self):
        """Return Journey storage for this config entry."""

        runtime_data = self._get_context_runtime_data()

        storage = runtime_data.get("journey_storage")

        if storage is None:
            raise HomeAssistantError(
                "Journey storage is not initialized"
            )

        return storage

    def _get_user_place_storage(self) -> FordTriplogUserPlaceStorage:
        """Return the user-place storage for this config entry."""

        if self._user_place_storage is not None:
            return self._user_place_storage

        runtime_data = self.hass.data.get(DOMAIN, {}).get(
            self._config_entry.entry_id, {}
        )
        coordinator = runtime_data.get("coordinator")
        storage = getattr(coordinator, "user_place_storage", None)
        if storage is None:
            raise HomeAssistantError("User place storage is not initialized")
        self._user_place_storage = storage
        return storage

    def _resolve_user_place_for_pause(
        self,
        current: Any,
        following: Any,
    ) -> dict[str, Any] | None:
        """Resolve one pause against cached user-defined places."""

        latitude = (
            getattr(current, "end_latitude", None)
            if getattr(current, "end_latitude", None) is not None
            else getattr(following, "start_latitude", None)
        )
        longitude = (
            getattr(current, "end_longitude", None)
            if getattr(current, "end_longitude", None) is not None
            else getattr(following, "start_longitude", None)
        )
        try:
            return self._get_user_place_storage().resolve_cached(
                latitude, longitude
            )
        except HomeAssistantError:
            return None

    @staticmethod
    def _pause_coordinates(
        current: Any,
        following: Any,
    ) -> tuple[float | None, float | None]:
        """Return the best coordinate pair for a pause."""

        latitude = (
            getattr(current, "end_latitude", None)
            if getattr(current, "end_latitude", None) is not None
            else getattr(following, "start_latitude", None)
        )
        longitude = (
            getattr(current, "end_longitude", None)
            if getattr(current, "end_longitude", None) is not None
            else getattr(following, "start_longitude", None)
        )
        try:
            if latitude is None or longitude is None:
                return None, None
            return float(latitude), float(longitude)
        except (TypeError, ValueError):
            return None, None

    @staticmethod
    def _pause_location(current: Any, following: Any) -> str:
        """Return the most useful automatic location for a pause."""

        return str(
            getattr(current, "end_location", None)
            or getattr(current, "end_address", None)
            or getattr(following, "start_location", None)
            or getattr(following, "start_address", None)
            or "—"
        )

    @staticmethod
    def _pause_time(value: Any) -> str:
        """Format one ISO timestamp for a compact selection label."""

        if not value:
            return "—"

        try:
            return datetime.fromisoformat(str(value)).strftime("%H:%M")
        except ValueError:
            return str(value)

    async def _async_get_pause_entries(self) -> list[dict[str, Any]]:
        """Return editable pauses from all archived journeys."""

        from .journey import build_pause_id

        entries: list[dict[str, Any]] = []
        journeys = await self._get_journey_storage().get_all_journeys()

        for journey in reversed(journeys):
            for current, following in zip(journey.items, journey.items[1:]):
                if not current.end_time or not following.start_time:
                    continue

                try:
                    start = datetime.fromisoformat(current.end_time)
                    end = datetime.fromisoformat(following.start_time)
                    duration_seconds = max(0, int((end - start).total_seconds()))
                except ValueError:
                    duration_seconds = 0

                if duration_seconds <= 0:
                    continue

                # Short gaps of up to three minutes directly before or after
                # a charging session are charging buffers, not editable
                # Journey pauses. Keep the Pause Editor consistent with the
                # Journey timeline and hide these entries here as well.
                if (
                    duration_seconds <= 180
                    and (
                        current.item_type == "charge"
                        or following.item_type == "charge"
                    )
                ):
                    continue

                pause_id = build_pause_id(current.item_id, following.item_id)
                override = dict(journey.pause_overrides.get(pause_id, {}))
                auto_place = self._resolve_user_place_for_pause(
                    current, following
                )
                pause_latitude, pause_longitude = self._pause_coordinates(
                    current, following
                )
                location = (
                    override.get("location")
                    or (auto_place or {}).get("name")
                    or self._pause_location(current, following)
                )
                title = override.get("title")
                date_text = str(journey.date or "—")
                time_text = (
                    f"{self._pause_time(current.end_time)}–"
                    f"{self._pause_time(following.start_time)}"
                )
                minutes = round(duration_seconds / 60)
                label_parts = [date_text, time_text, f"{minutes} min", str(location)]
                if title:
                    label_parts.append(str(title))

                entries.append(
                    {
                        "value": f"{journey.journey_id}::{pause_id}",
                        "label": " · ".join(label_parts),
                        "journey_id": journey.journey_id,
                        "pause_id": pause_id,
                        "date": date_text,
                        "start_time": self._pause_time(current.end_time),
                        "_sort_time": (
                            dt_util.parse_datetime(str(current.end_time))
                            or datetime.min.replace(tzinfo=dt_util.UTC)
                        ),
                        "title": str(title or ""),
                        "location": str(location or "—"),
                        "category": str(
                            override.get("category")
                            or (auto_place or {}).get("category")
                            or ""
                        ),
                        "note": str(
                            override.get("note")
                            or (auto_place or {}).get("description")
                            or ""
                        ),
                        "user_place_id": (auto_place or {}).get("place_id"),
                        "latitude": pause_latitude,
                        "longitude": pause_longitude,
                        "cost_total": override.get("cost_total"),
                        "currency": str(override.get("currency") or ""),
                    }
                )

        # Show newest pauses first, independent of Journey/archive ordering.
        # Sort by parsed timestamps instead of ISO strings so timezone offsets
        # cannot reverse otherwise correctly ordered pauses.
        entries.sort(
            key=lambda entry: entry.get(
                "_sort_time",
                datetime.min.replace(tzinfo=dt_util.UTC),
            ).timestamp(),
            reverse=True,
        )
        for entry in entries:
            entry.pop("_sort_time", None)

        return entries

    async def async_step_pause_management(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show pause navigation."""

        return self.async_show_menu(
            step_id="pause_management",
            menu_options=[
                "pause_selection",
                "init",
            ],
        )

    async def async_step_pause_selection(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select one automatically detected Journey pause."""

        errors: dict[str, str] = {}

        try:
            pauses = await self._async_get_pause_entries()
        except (HomeAssistantError, OSError, ValueError):
            pauses = []
            errors["base"] = "pause_load_failed"

        if user_input is not None:
            selection = str(
                user_input.get(CONF_PAUSE_SELECTION) or ""
            )
            if selection == SELECTION_BACK:
                return await self.async_step_pause_management()

            if not errors and selection:
                try:
                    journey_id, pause_id = selection.split("::", 1)
                except ValueError:
                    errors["base"] = "pause_invalid_selection"
                else:
                    self._selected_pause_journey_id = journey_id
                    self._selected_pause_id = pause_id
                    return await self.async_step_pause_detail()

        schema: dict[Any, Any] = {}
        options = [
            selector.SelectOptionDict(
                value=SELECTION_BACK,
                label=await self._selection_back_label(),
            ),
            *[
                selector.SelectOptionDict(
                    value=pause["value"],
                    label=pause["label"],
                )
                for pause in pauses
            ],
        ]
        if options:
            schema[
                vol.Required(
                    CONF_PAUSE_SELECTION,
                    default=options[0]["value"],
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        return self.async_show_form(
            step_id="pause_selection",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={"pause_count": str(len(pauses))},
        )

    async def _async_get_selected_pause_entry(self) -> dict[str, Any] | None:
        """Return the currently selected pause entry."""

        if not self._selected_pause_journey_id or not self._selected_pause_id:
            return None

        entries = await self._async_get_pause_entries()
        return next(
            (
                entry
                for entry in entries
                if str(entry.get("journey_id") or "")
                == self._selected_pause_journey_id
                and str(entry.get("pause_id") or "")
                == self._selected_pause_id
            ),
            None,
        )

    async def async_step_pause_detail(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the selected pause as a compact navigation hub."""

        pause = await self._async_get_selected_pause_entry()
        if pause is None:
            self._selected_pause_journey_id = None
            self._selected_pause_id = None
            return await self.async_step_pause_selection()

        receipts = [
            receipt
            for receipt in await self._get_receipt_storage().async_list()
            if str(receipt.get("target_type") or "") == RECEIPT_TARGET_PAUSE
            and str(receipt.get("target_id") or "") == self._selected_pause_id
        ]

        menu_options = [
            "pause_edit",
            "pause_receipts",
        ]
        if pause.get("latitude") is not None and pause.get("longitude") is not None:
            menu_options.append("pause_save_place")
        menu_options.append("pause_selection")

        return self.async_show_menu(
            step_id="pause_detail",
            menu_options=menu_options,
            description_placeholders={
                "date": str(pause.get("date") or "—"),
                "start_time": str(pause.get("start_time") or "—"),
                "location": str(pause.get("location") or "—"),
                "title": str(pause.get("title") or "—"),
                "receipt_count": str(len(receipts)),
            },
        )

    async def async_step_pause_save_place(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Save the selected pause location as a user-defined place."""

        pause = await self._async_get_selected_pause_entry()
        if pause is None:
            return await self.async_step_pause_selection()

        latitude = pause.get("latitude")
        longitude = pause.get("longitude")
        if latitude is None or longitude is None:
            return self.async_show_form(
                step_id="pause_save_place",
                data_schema=vol.Schema({}),
                errors={"base": "pause_place_no_coordinates"},
                description_placeholders={
                    "location": str(pause.get("location") or "—"),
                    "latitude": "—",
                    "longitude": "—",
                },
            )

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self._get_user_place_storage().async_add(
                    {
                        "name": user_input.get(CONF_USER_PLACE_NAME),
                        "category": user_input.get(CONF_USER_PLACE_CATEGORY, ""),
                        "description": user_input.get(
                            CONF_USER_PLACE_DESCRIPTION, ""
                        ),
                        "latitude": latitude,
                        "longitude": longitude,
                        "radius_m": user_input.get(
                            CONF_USER_PLACE_RADIUS, DEFAULT_USER_PLACE_RADIUS_M
                        ),
                        "icon": user_input.get(CONF_USER_PLACE_ICON, ""),
                    }
                )
            except UserPlaceDuplicateError:
                errors["base"] = "user_place_duplicate"
            except (HomeAssistantError, OSError, ValueError):
                errors["base"] = "user_place_save_failed"
            else:
                # Re-open the pause so the freshly cached place is applied
                # immediately to its automatic location/category/description.
                return await self.async_step_pause_detail()

        suggested_name = str(pause.get("location") or "").strip()
        if suggested_name == "—":
            suggested_name = ""

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_USER_PLACE_NAME,
                    default=suggested_name,
                ): selector.TextSelector(),
                vol.Optional(
                    CONF_USER_PLACE_CATEGORY,
                    default=str(pause.get("category") or ""),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            "Arbeit",
                            "Einkaufen",
                            "Freizeit",
                            "Restaurant",
                            "Kunde",
                            "Familie",
                            "Sport",
                            "Parken",
                            "Übernachtung",
                        ],
                        custom_value=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(
                    CONF_USER_PLACE_DESCRIPTION,
                    default=str(pause.get("note") or ""),
                ): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                ),
                vol.Required(
                    CONF_USER_PLACE_RADIUS,
                    default=DEFAULT_USER_PLACE_RADIUS_M,
                ): vol.All(vol.Coerce(int), vol.Range(min=10, max=5000)),
                vol.Optional(
                    CONF_USER_PLACE_ICON,
                    default="",
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=USER_PLACE_ICON_OPTIONS,
                        custom_value=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )

        return self.async_show_form(
            step_id="pause_save_place",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "location": str(pause.get("location") or "—"),
                "latitude": f"{float(latitude):.6f}",
                "longitude": f"{float(longitude):.6f}",
            },
        )

    async def async_step_pause_receipts(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show receipt actions for the selected pause."""

        pause = await self._async_get_selected_pause_entry()
        if pause is None:
            return await self.async_step_pause_selection()

        receipts = [
            receipt
            for receipt in await self._get_receipt_storage().async_list()
            if str(receipt.get("target_type") or "") == RECEIPT_TARGET_PAUSE
            and str(receipt.get("target_id") or "") == self._selected_pause_id
        ]
        ui_text = await self._async_get_ui_translations()

        if receipts:
            lines = []
            for receipt in receipts[:10]:
                created_value = (
                    receipt.get("created_at")
                    or receipt.get("created")
                    or receipt.get("uploaded_at")
                )
                created = None
                if created_value:
                    try:
                        created = datetime.fromisoformat(
                            str(created_value).replace("Z", "+00:00")
                        )
                    except (TypeError, ValueError):
                        created = None

                if created is not None:
                    if created.tzinfo is None:
                        created = created.replace(
                            tzinfo=dt_util.DEFAULT_TIME_ZONE
                        )
                    local_created = dt_util.as_local(created)
                    receipt_date = local_created.strftime("%d.%m.%Y %H:%M")
                else:
                    receipt_date = str(pause.get("date") or "—")

                note = str(receipt.get("note") or "").strip()
                label = note or ui_text["receipt"]
                lines.append(f"{receipt_date} · {label}")

            receipt_summary = "\n".join(lines)
            if len(receipts) > 10:
                receipt_summary += (
                    f"\n… +{len(receipts) - 10} {ui_text['receipt_more']}"
                )
        else:
            receipt_summary = ui_text["receipt_none"]

        return self.async_show_menu(
            step_id="pause_receipts",
            menu_options=[
                "pause_receipt_upload",
                "pause_receipt_list",
                "pause_detail",
            ],
            description_placeholders={
                "receipt_count": str(len(receipts)),
                "receipt_summary": receipt_summary,
                "ocr_status": (
                    ui_text["ocr_enabled"]
                    if bool(self._options.get(CONF_OCR_ENABLED, False))
                    else ui_text["ocr_disabled"]
                ),
            },
        )

    async def async_step_pause_receipt_upload(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Attach a receipt directly to the currently selected pause."""

        pause = await self._async_get_selected_pause_entry()
        if pause is None:
            return await self.async_step_pause_selection()

        errors: dict[str, str] = {}

        if user_input is not None:
            uploaded_file_id = user_input[CONF_RECEIPT_FILE]
            pause_id = self._selected_pause_id
            try:
                with process_uploaded_file(
                    self.hass,
                    uploaded_file_id,
                ) as uploaded_path:
                    receipt = await self._get_receipt_storage().async_import(
                        uploaded_path,
                        target_type=RECEIPT_TARGET_PAUSE,
                        target_id=pause_id,
                        original_name=uploaded_path.name,
                        note=str(user_input.get(CONF_RECEIPT_NOTE) or ""),
                    )
            except (HomeAssistantError, OSError, ValueError):
                _LOGGER.exception(
                    "Unable to attach receipt to pause: journey_id=%s pause_id=%s",
                    self._selected_pause_journey_id,
                    pause_id,
                )
                errors["base"] = "receipt_import_failed"
            else:
                receipt_id = str(receipt.get("receipt_id") or "")
                self._selected_receipt_id = receipt_id or None

                return await self.async_step_pause_receipts()

        ui_text = await self._async_get_ui_translations()
        return self.async_show_form(
            step_id="pause_receipt_upload",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_RECEIPT_FILE,
                    ): selector.FileSelector(
                        selector.FileSelectorConfig(
                            accept=(
                                ".pdf,.jpg,.jpeg,.png,.webp,"
                                "application/pdf,image/jpeg,image/png,image/webp"
                            )
                        )
                    ),
                    vol.Optional(
                        CONF_RECEIPT_NOTE,
                        default="",
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(multiline=True)
                    ),
                }
            ),
            errors=errors,
            description_placeholders={
                "date": str(pause.get("date") or "—"),
                "location": str(pause.get("location") or "—"),
                "pause_id": str(self._selected_pause_id or ""),
            },
        )

    async def async_step_pause_receipt_list(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select one receipt attached to the currently selected pause."""

        if not self._selected_pause_id:
            return await self.async_step_pause_selection()

        errors: dict[str, str] = {}
        try:
            contexts = await self._async_receipt_contexts()
            receipts = [
                receipt
                for receipt in contexts
                if str(receipt.get("target_type") or "") == RECEIPT_TARGET_PAUSE
                and str(receipt.get("target_id") or "") == self._selected_pause_id
            ]
        except (HomeAssistantError, OSError, ValueError):
            receipts = []
            errors["base"] = "receipt_load_failed"

        options = [
            selector.SelectOptionDict(
                value=SELECTION_BACK,
                label=await self._selection_back_label(),
            ),
            *[
                selector.SelectOptionDict(
                    value=str(receipt.get("receipt_id")),
                    label=str(receipt.get("display_label")),
                )
                for receipt in receipts
                if receipt.get("receipt_id")
            ],
        ]

        if user_input is not None:
            selected = str(
                user_input.get(CONF_RECEIPT_SELECTION) or ""
            )
            if selected == SELECTION_BACK:
                return await self.async_step_pause_receipts()
            if selected and not errors:
                self._selected_receipt_id = selected
                self._receipt_target_type = RECEIPT_TARGET_PAUSE
                return await self.async_step_receipt_detail()

        return self.async_show_form(
            step_id="pause_receipt_list",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_RECEIPT_SELECTION,
                        default=options[0]["value"],
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={
                "receipt_count": str(len(receipts)),
            },
        )

    async def async_step_pause_edit(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Edit one Journey pause."""

        if not self._selected_pause_journey_id or not self._selected_pause_id:
            return await self.async_step_pause_selection()

        errors: dict[str, str] = {}
        journey = await self._get_journey_storage().load_journey_by_id(
            self._selected_pause_journey_id
        )
        if journey is None:
            errors["base"] = "pause_journey_not_found"
            return self.async_show_form(
                step_id="pause_edit",
                data_schema=vol.Schema({}),
                errors=errors,
            )

        override = dict(
            journey.pause_overrides.get(self._selected_pause_id, {})
        )
        pause_text = await self._async_get_pause_translations()

        if user_input is not None:
            action = user_input.get(CONF_PAUSE_ACTION, PAUSE_ACTION_SAVE)

            if action == PAUSE_ACTION_BACK:
                self._selected_pause_journey_id = None
                self._selected_pause_id = None
                return await self.async_step_pause_selection()

            service = (
                "clear_pause_edit"
                if action == PAUSE_ACTION_CLEAR
                else "edit_pause"
            )
            service_data: dict[str, Any] = {
                "entry_id": self._get_context_entry_id(),
                "journey_id": self._selected_pause_journey_id,
                "pause_id": self._selected_pause_id,
            }

            if action == PAUSE_ACTION_SAVE:
                service_data.update(
                    {
                        "category": user_input.get(CONF_PAUSE_CATEGORY, ""),
                        "title": user_input.get(CONF_PAUSE_TITLE, ""),
                        "note": user_input.get(CONF_PAUSE_NOTE, ""),
                        "location": user_input.get(CONF_PAUSE_LOCATION, ""),
                        "cost_total": user_input.get(CONF_PAUSE_COST_TOTAL),
                        "currency": user_input.get(CONF_PAUSE_CURRENCY, "CHF"),
                    }
                )

            try:
                await self.hass.services.async_call(
                    DOMAIN,
                    service,
                    service_data,
                    blocking=True,
                    return_response=True,
                )
            except (HomeAssistantError, ValueError):
                errors["base"] = "pause_save_failed"
            else:
                return await self.async_step_pause_detail()

        fields: dict[Any, Any] = {
            vol.Optional(
                CONF_PAUSE_CATEGORY,
                default=str(override.get("category") or "other"),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        "food",
                        "shopping",
                        "leisure",
                        "work",
                        "parking",
                        "overnight",
                        "other",
                    ],
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_PAUSE_TITLE,
                default=str(override.get("title") or ""),
            ): selector.TextSelector(),
            vol.Optional(
                CONF_PAUSE_NOTE,
                default=str(override.get("note") or ""),
            ): selector.TextSelector(
                selector.TextSelectorConfig(multiline=True)
            ),
            vol.Optional(
                CONF_PAUSE_LOCATION,
                default=str(override.get("location") or ""),
            ): selector.TextSelector(),
            vol.Optional(
                CONF_PAUSE_COST_TOTAL,
                default=override.get("cost_total", 0),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    step=0.01,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_PAUSE_CURRENCY,
                default=str(override.get("currency") or "CHF"),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=["CHF", "EUR", "GBP", "USD"],
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_PAUSE_ACTION,
                default=PAUSE_ACTION_SAVE,
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(
                            value=PAUSE_ACTION_SAVE,
                            label=pause_text["save"],
                        ),
                        selector.SelectOptionDict(
                            value=PAUSE_ACTION_CLEAR,
                            label=pause_text["clear"],
                        ),
                        selector.SelectOptionDict(
                            value=PAUSE_ACTION_BACK,
                            label=pause_text["back"],
                        ),
                    ],
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
        }

        return self.async_show_form(
            step_id="pause_edit",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={
                "journey_id": self._selected_pause_journey_id,
                "pause_id": self._selected_pause_id,
                "current_title": str(override.get("title") or "—"),
            },
        )

    async def async_step_pause_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the result of a pause edit."""

        if user_input is not None:
            return await self.async_step_pause_management()

        return self.async_show_form(
            step_id="pause_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._pause_result,
        )

    async def _selection_back_label(self) -> str:
        """Return the translated label for selection-form back entries."""

        return (await self._async_get_ui_translations())["selection_back"]

    def _get_receipt_storage(self) -> FordTriplogReceiptStorage:
        """Return initialized receipt storage for this config entry."""

        runtime_data = self._get_context_runtime_data()
        storage = runtime_data.get("receipt_storage")
        if storage is None:
            raise HomeAssistantError("Receipt storage is not initialized")
        return storage

    async def async_step_parser_profiles(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """List custom parser profiles and open the selected profile."""
        profiles = await self._get_receipt_storage().async_list_user_parser_profiles()
        if not profiles:
            return self.async_show_menu(
                step_id="parser_profiles_empty", menu_options=["settings"]
            )

        options = [
            {"value": profile["profile_id"], "label": profile.get("name") or profile["profile_id"]}
            for profile in profiles
        ]
        if user_input is not None:
            selected_id = user_input["profile_id"]
            for profile in profiles:
                if profile["profile_id"] == selected_id:
                    self._selected_parser_profile = profile
                    return await self.async_step_parser_profile_actions()

        return self.async_show_form(
            step_id="parser_profiles",
            data_schema=vol.Schema(
                {vol.Required("profile_id"): selector.SelectSelector({"options": options})}
            ),
        )

    async def async_step_parser_profile_actions(self, user_input=None) -> ConfigFlowResult:
        """Show available actions for the selected custom profile."""
        profile = self._selected_parser_profile
        return self.async_show_menu(
            step_id="parser_profile_actions",
            menu_options=["parser_profile_edit", "parser_profile_delete", "parser_profiles"],
            description_placeholders={"profile": profile.get("name") or profile["profile_id"]},
        )

    async def async_step_parser_profile_edit(self, user_input=None) -> ConfigFlowResult:
        """Display the complete profile and save validated rule edits."""
        profile = self._selected_parser_profile
        payload = json.dumps(profile, ensure_ascii=False, indent=2)
        errors = {}
        if user_input is not None:
            payload = user_input["profile_json"]
            try:
                updated = json.loads(payload)
                if (
                    not isinstance(updated, dict)
                    or updated.get("profile_id") != profile["profile_id"]
                    or not isinstance(updated.get("name"), str)
                    or not updated["name"].strip()
                    or not isinstance(updated.get("match"), dict)
                    or not isinstance(updated.get("fields"), dict)
                ):
                    raise ValueError("Invalid profile structure")

                match = updated["match"]
                for key in ("required_contains", "optional_contains"):
                    terms = match.get(key, [])
                    if not isinstance(terms, list) or any(
                        not isinstance(term, str) or not term.strip() for term in terms
                    ):
                        raise ValueError("Invalid match terms")
                if not match.get("required_contains") and not match.get("optional_contains"):
                    raise ValueError("Missing match terms")
                if not 0 < float(updated.get("match_threshold", 0.6)) <= 1:
                    raise ValueError("Invalid match threshold")
                int(updated.get("priority", 0))
                for rule in updated["fields"].values():
                    if not isinstance(rule, dict):
                        raise ValueError("Invalid field rule")
                    patterns = rule.get("patterns", [])
                    if isinstance(patterns, str):
                        patterns = [patterns]
                    if not isinstance(patterns, list):
                        raise ValueError("Invalid field patterns")
                    for pattern in patterns:
                        compiled = re.compile(pattern)
                        if compiled.groups and not rule.get("join_groups"):
                            if not 0 <= int(rule.get("group", 1)) <= compiled.groups:
                                raise ValueError("Invalid regex group")
            except (ValueError, TypeError, OverflowError, re.error):
                errors["base"] = "invalid_parser_profile"
            else:
                try:
                    await self._get_receipt_storage().async_create_user_parser_profile(updated)
                except (OSError, sqlite3.Error):
                    errors["base"] = "parser_profile_write_failed"
                else:
                    return await self.async_step_parser_profiles()

        return self.async_show_form(
            step_id="parser_profile_edit",
            data_schema=vol.Schema(
                {
                    vol.Required("profile_json", default=payload): selector.TextSelector(
                        selector.TextSelectorConfig(multiline=True)
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_parser_profile_delete(self, user_input=None) -> ConfigFlowResult:
        """Confirm deletion of the selected custom profile."""
        profile = self._selected_parser_profile
        errors = {}
        if user_input is not None:
            if not user_input.get("confirm"):
                return await self.async_step_parser_profile_actions()
            try:
                await self._get_receipt_storage().async_delete_user_parser_profile(
                    profile["profile_id"]
                )
            except (OSError, sqlite3.Error):
                errors["base"] = "parser_profile_write_failed"
            else:
                return await self.async_step_parser_profiles()

        return self.async_show_form(
            step_id="parser_profile_delete",
            data_schema=vol.Schema(
                {vol.Required("confirm", default=False): selector.BooleanSelector()}
            ),
            errors=errors,
            description_placeholders={"profile": profile.get("name") or profile["profile_id"]},
        )

    async def async_step_receipt_management(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show receipt management actions."""

        menu_options: list[str] = []
        if bool(self._options.get(CONF_OCR_ENABLED, False)):
            menu_options.append("receipt_ocr")
        menu_options.extend(
            [
                "receipt_import_type",
                "receipt_list",
                "receipt_apply",
                "receipt_delete",
            ]
        )

        return self.async_show_menu(
            step_id="receipt_management",
            menu_options=menu_options,
        )

    async def async_step_ocr_settings(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Configure and test the optional external OCR service."""

        errors: dict[str, str] = {}

        if user_input is not None:
            enabled = bool(user_input.get(CONF_OCR_ENABLED, False))
            url = str(user_input.get(CONF_OCR_URL) or "").strip().rstrip("/")
            api_key = str(user_input.get(CONF_OCR_API_KEY) or "").strip()
            timeout_seconds = int(user_input.get(CONF_OCR_TIMEOUT, 15))

            if enabled:
                try:
                    client = FordTriplogOCRClient(
                        async_get_clientsession(self.hass),
                        url,
                        api_key,
                        timeout_seconds,
                    )
                    health = await client.async_health()
                except ValueError:
                    errors["base"] = "ocr_invalid_url"
                except FordTriplogOCRAuthenticationError:
                    errors["base"] = "ocr_authentication_failed"
                except FordTriplogOCRConnectionError:
                    errors["base"] = "ocr_connection_failed"
                except FordTriplogOCRResponseError:
                    errors["base"] = "ocr_invalid_response"
                else:
                    updated_options = dict(self._config_entry.options)
                    updated_options.update(
                        {
                            CONF_OCR_ENABLED: True,
                            CONF_OCR_URL: client.base_url,
                            CONF_OCR_API_KEY: api_key,
                            CONF_OCR_TIMEOUT: timeout_seconds,
                        }
                    )
                    self.hass.config_entries.async_update_entry(
                        self._config_entry,
                        options=updated_options,
                    )
                    self._options.update(updated_options)
                    self._ocr_connection_result = {
                        "service": health.service,
                        "version": health.version,
                        "engine": health.engine,
                        "url": client.base_url,
                        "max_file_mb": (
                            str(health.max_file_mb)
                            if health.max_file_mb is not None
                            else "—"
                        ),
                        "pdf_mode": (
                            (await self._async_get_ui_translations())[
                                "ocr_pdf_first_page"
                            ]
                            if health.pdf_first_page_only
                            else (await self._async_get_ui_translations())[
                                "ocr_pdf_all_pages"
                            ]
                        ),
                    }
                    return await self.async_step_ocr_connection_result()
            else:
                updated_options = dict(self._config_entry.options)
                updated_options.update(
                    {
                        CONF_OCR_ENABLED: False,
                        CONF_OCR_URL: url,
                        CONF_OCR_API_KEY: api_key,
                        CONF_OCR_TIMEOUT: timeout_seconds,
                    }
                )
                self.hass.config_entries.async_update_entry(
                    self._config_entry,
                    options=updated_options,
                )
                self._options.update(updated_options)
                self._ocr_connection_result = {
                    "service": (await self._async_get_ui_translations())[
                        "ocr_service_disabled"
                    ],
                    "version": "—",
                    "engine": "—",
                    "url": url or "—",
                    "max_file_mb": "—",
                    "pdf_mode": "—",
                }
                return await self.async_step_ocr_connection_result()

        current_enabled = bool(
            self._options.get(CONF_OCR_ENABLED, False)
        )
        current_url = str(
            self._options.get(CONF_OCR_URL, "http://")
        )
        current_api_key = str(
            self._options.get(CONF_OCR_API_KEY, "")
        )
        current_timeout = int(
            self._options.get(CONF_OCR_TIMEOUT, 15)
        )

        return self.async_show_form(
            step_id="ocr_settings",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_OCR_ENABLED,
                        default=current_enabled,
                    ): selector.BooleanSelector(),
                    vol.Required(
                        CONF_OCR_URL,
                        default=current_url,
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.URL,
                        )
                    ),
                    vol.Optional(
                        CONF_OCR_API_KEY,
                        default=current_api_key,
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.PASSWORD,
                        )
                    ),
                    vol.Required(
                        CONF_OCR_TIMEOUT,
                        default=current_timeout,
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=3,
                            max=120,
                            step=1,
                            unit_of_measurement="s",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_ocr_connection_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the external OCR connection result."""

        if user_input is not None:
            return await self.async_step_settings()

        return self.async_show_form(
            step_id="ocr_connection_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._ocr_connection_result,
        )

    async def async_step_receipt_import_type(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Choose whether a receipt belongs to a pause or charge."""

        if user_input is not None:
            self._receipt_target_type = str(
                user_input[CONF_RECEIPT_TARGET_TYPE]
            )
            return await self.async_step_receipt_import()

        return self.async_show_form(
            step_id="receipt_import_type",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_RECEIPT_TARGET_TYPE,
                        default=RECEIPT_TARGET_PAUSE,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                RECEIPT_TARGET_PAUSE,
                                RECEIPT_TARGET_CHARGE,
                            ],
                            translation_key="receipt_target_type",
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def _async_get_receipt_target_options(
        self,
    ) -> list[selector.SelectOptionDict]:
        """Return selectable receipt targets."""

        if self._receipt_target_type == RECEIPT_TARGET_PAUSE:
            entries = await self._async_get_pause_entries()
            return [
                selector.SelectOptionDict(
                    value=str(entry["pause_id"]),
                    label=str(entry["label"]),
                )
                for entry in entries
            ]

        if self._receipt_target_type == RECEIPT_TARGET_CHARGE:
            charges = await self._get_charge_manager().async_get_charges()
            return [
                selector.SelectOptionDict(
                    value=str(charge.charge_id),
                    label=await self._format_charge_label(charge),
                )
                for charge in charges
                if charge.charge_id
            ]

        return []

    async def async_step_receipt_import(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Upload and attach one receipt."""

        if self._receipt_target_type not in (
            RECEIPT_TARGET_PAUSE,
            RECEIPT_TARGET_CHARGE,
        ):
            return await self.async_step_receipt_import_type()

        errors: dict[str, str] = {}
        try:
            targets = await self._async_get_receipt_target_options()
        except (HomeAssistantError, OSError, ValueError):
            targets = []
            errors["base"] = "receipt_target_load_failed"

        if not targets and not errors:
            errors["base"] = "receipt_no_targets"

        if user_input is not None and not errors:
            uploaded_file_id = user_input[CONF_RECEIPT_FILE]
            target_id = str(user_input[CONF_RECEIPT_TARGET])
            try:
                with process_uploaded_file(
                    self.hass,
                    uploaded_file_id,
                ) as uploaded_path:
                    receipt = await self._get_receipt_storage().async_import(
                        uploaded_path,
                        target_type=self._receipt_target_type,
                        target_id=target_id,
                        original_name=uploaded_path.name,
                        note=str(user_input.get(CONF_RECEIPT_NOTE) or ""),
                    )
            except (HomeAssistantError, OSError, ValueError):
                errors["base"] = "receipt_import_failed"
            else:
                self._receipt_result = {
                    "filename": str(receipt.get("original_filename") or receipt.get("filename") or ""),
                    "target_id": target_id,
                }
                return await self.async_step_receipt_result()

        schema: dict[Any, Any] = {}
        if targets:
            schema[
                vol.Required(
                    CONF_RECEIPT_TARGET,
                    default=targets[0]["value"],
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=targets,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
            schema[
                vol.Required(CONF_RECEIPT_FILE)
            ] = selector.FileSelector(
                selector.FileSelectorConfig(
                    accept=".pdf,.jpg,.jpeg,.png,.webp,application/pdf,image/jpeg,image/png,image/webp"
                )
            )
            schema[
                vol.Optional(CONF_RECEIPT_NOTE, default="")
            ] = selector.TextSelector(
                selector.TextSelectorConfig(multiline=True)
            )

        return self.async_show_form(
            step_id="receipt_import",
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def _async_receipt_contexts(self) -> list[dict[str, Any]]:
        """Return receipts enriched with their pause or charge context."""

        ui_text = await self._async_get_ui_translations()
        receipts = await self._get_receipt_storage().async_list()
        pauses = {
            str(entry["pause_id"]): entry
            for entry in await self._async_get_pause_entries()
        }
        charges = {
            str(charge.charge_id): charge
            for charge in await self._get_charge_manager().async_get_charges()
            if charge.charge_id
        }

        enriched: list[dict[str, Any]] = []
        for receipt in receipts:
            item = dict(receipt)
            target_type = str(item.get("target_type") or "")
            target_id = str(item.get("target_id") or "")

            if target_type == RECEIPT_TARGET_PAUSE:
                pause = pauses.get(target_id, {})
                date_text = str(pause.get("date") or "—")
                time_text = str(pause.get("start_time") or "—")
                title = str(pause.get("title") or "Pause")
                location = str(pause.get("location") or "—")
                amount = pause.get("cost_total")
                currency = str(pause.get("currency") or "")
                label = f"⏸️ {date_text} {time_text} · {title} · {location}"
                kind = "Pause"
                soc = "—"
                energy = "—"
            else:
                charge = charges.get(target_id)
                date_text = self._format_charge_datetime(
                    getattr(charge, "start_time", None)
                ) if charge else "—"
                time_text = ""
                location = await self._charge_location(charge) if charge else "—"
                title = location
                amount = getattr(charge, "cost_total", None) if charge else None
                currency = str(getattr(charge, "currency", None) or "") if charge else ""
                start_soc = getattr(charge, "start_soc", None) if charge else None
                end_soc = getattr(charge, "end_soc", None) if charge else None
                soc = (
                    f"{self._format_optional_number(start_soc, 0)} % → "
                    f"{self._format_optional_number(end_soc, 0)} %"
                )
                display_energy = (
                    getattr(charge, "energy_billed_kwh", None)
                    if charge else None
                )
                if display_energy is None and charge:
                    display_energy = getattr(charge, "energy_added_kwh", None)
                energy = (
                    f"{self._format_optional_number(display_energy, 2)} kWh"
                    if charge else "—"
                )
                label = f"⚡ {date_text} · {location}"
                kind = ui_text["charge"]

            try:
                cost = f"{float(amount):.2f} {currency}".strip() if amount is not None else "—"
            except (TypeError, ValueError):
                cost = "—"

            item.update({
                "display_label": label,
                "display_type": kind,
                "display_date": date_text,
                "display_time": time_text,
                "display_title": title,
                "display_location": location,
                "display_cost": cost,
                "display_soc": soc,
                "display_energy": energy,
            })
            enriched.append(item)

        enriched.sort(
            key=lambda value: str(value.get("created_at") or ""),
            reverse=True,
        )
        return enriched

    async def async_step_receipt_list(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select a receipt using its associated trip context."""

        errors: dict[str, str] = {}
        try:
            receipts = await self._async_receipt_contexts()
        except (HomeAssistantError, OSError, ValueError):
            receipts = []
            errors["base"] = "receipt_load_failed"

        options = [
            selector.SelectOptionDict(
                value=str(receipt.get("receipt_id")),
                label=str(receipt.get("display_label")),
            )
            for receipt in receipts
            if receipt.get("receipt_id")
        ]
        if not options and not errors:
            errors["base"] = "receipt_none_available"

        if user_input is not None and not errors:
            self._selected_receipt_id = str(
                user_input[CONF_RECEIPT_SELECTION]
            )
            return await self.async_step_receipt_detail()

        schema: dict[Any, Any] = {}
        if options:
            schema[
                vol.Required(
                    CONF_RECEIPT_SELECTION,
                    default=options[0]["value"],
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        return self.async_show_form(
            step_id="receipt_list",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={"receipt_count": str(len(options))},
        )

    @staticmethod
    def _format_receipt_ocr_status(
        value: Any,
        ui_text: dict[str, str],
    ) -> str:
        """Return a translated OCR status label."""

        status = str(value or "not_started").strip().lower()
        labels = {
            "not_started": ui_text["receipt_status_not_started"],
            "queued": ui_text["receipt_status_queued"],
            "running": ui_text["receipt_status_running"],
            "completed": ui_text["receipt_status_completed"],
            "failed": ui_text["receipt_status_failed"],
        }
        return labels.get(status, status or "—")

    async def async_step_receipt_detail(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show receipt details and offer an external browser step."""

        if user_input is not None:
            action = str(
                user_input.get(
                    CONF_RECEIPT_DETAIL_ACTION,
                    RECEIPT_DETAIL_OPEN,
                )
            )
            if action == RECEIPT_DETAIL_BACK:
                self._selected_receipt_url = None
                if (
                    self._receipt_target_type == RECEIPT_TARGET_PAUSE
                    and self._selected_pause_id
                ):
                    return await self.async_step_pause_receipt_list()
                return await self.async_step_receipt_list()
            if (
                action == RECEIPT_DETAIL_DELETE
                and self._receipt_target_type == RECEIPT_TARGET_PAUSE
                and self._selected_pause_id
            ):
                return await self.async_step_pause_receipt_delete()
            return await self.async_step_receipt_open()

        receipt_id = str(self._selected_receipt_id or "")
        receipts = await self._async_receipt_contexts()
        receipt = next(
            (
                item
                for item in receipts
                if str(item.get("receipt_id")) == receipt_id
            ),
            None,
        )
        if receipt is None:
            return self.async_show_form(
                step_id="receipt_detail",
                data_schema=vol.Schema({}),
                errors={"base": "receipt_not_found"},
            )

        size_bytes = int(receipt.get("size_bytes") or 0)
        size_text = (
            f"{size_bytes / 1024 / 1024:.1f} MB"
            if size_bytes >= 1024 * 1024
            else f"{max(1, round(size_bytes / 1024))} KB"
        )
        media_type = str(receipt.get("media_type") or "").lower()
        original_filename = str(
            receipt.get("original_filename")
            or receipt.get("filename")
            or ""
        )
        suffix = Path(original_filename).suffix.lower()

        ui_text = await self._async_get_ui_translations()

        if media_type == "application/pdf" or suffix == ".pdf":
            document_type = ui_text["document_pdf"]
        elif media_type.startswith("image/") or suffix in {
            ".jpg",
            ".jpeg",
            ".png",
            ".webp",
        }:
            document_type = ui_text["document_image"]
        else:
            document_type = ui_text["document_generic"]

        receipt_path = f"/api/ford_triplog/receipts/{receipt_id}"
        signed_path = async_sign_path(
            self.hass,
            receipt_path,
            timedelta(minutes=10),
            use_content_user=True,
        )
        try:
            base_url = get_url(
                self.hass,
                allow_internal=True,
                allow_external=True,
                allow_cloud=True,
                allow_ip=True,
                prefer_external=True,
            ).rstrip("/")
            self._selected_receipt_url = f"{base_url}{signed_path}"
        except NoURLAvailableError:
            self._selected_receipt_url = signed_path

        return self.async_show_form(
            step_id=(
                "pause_receipt_detail"
                if self._receipt_target_type == RECEIPT_TARGET_PAUSE
                else "receipt_detail"
            ),
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_RECEIPT_DETAIL_ACTION,
                        default=RECEIPT_DETAIL_OPEN,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=RECEIPT_DETAIL_OPEN,
                                    label=ui_text["receipt_open_browser"],
                                ),
                                *(
                                    [
                                        selector.SelectOptionDict(
                                            value=RECEIPT_DETAIL_DELETE,
                                            label=ui_text["receipt_delete"],
                                        )
                                    ]
                                    if self._receipt_target_type
                                    == RECEIPT_TARGET_PAUSE
                                    else []
                                ),
                                selector.SelectOptionDict(
                                    value=RECEIPT_DETAIL_BACK,
                                    label=ui_text["receipt_back_list"],
                                ),
                            ],
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            description_placeholders={
                "type": str(receipt.get("display_type") or "—"),
                "date": str(receipt.get("display_date") or "—"),
                "title": str(receipt.get("display_title") or "—"),
                "location": str(receipt.get("display_location") or "—"),
                "soc": str(receipt.get("display_soc") or "—"),
                "energy": str(receipt.get("display_energy") or "—"),
                "cost": str(receipt.get("display_cost") or "—"),
                "document_type": document_type,
                "filename": document_type,
                "size": size_text,
                "ocr_status": self._format_receipt_ocr_status(
                    receipt.get("ocr_status"),
                    ui_text,
                ),
            },
        )

    async def async_step_pause_receipt_detail(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle the pause-specific receipt detail step."""

        return await self.async_step_receipt_detail(user_input)

    async def async_step_pause_receipt_delete(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Confirm and permanently delete the selected pause receipt."""

        receipt_id = str(self._selected_receipt_id or "")
        receipts = await self._async_receipt_contexts()
        receipt = next(
            (
                item
                for item in receipts
                if str(item.get("receipt_id") or "") == receipt_id
                and str(item.get("target_type") or "") == RECEIPT_TARGET_PAUSE
                and str(item.get("target_id") or "") == self._selected_pause_id
            ),
            None,
        )
        if receipt is None:
            return self.async_show_form(
                step_id="pause_receipt_delete",
                data_schema=vol.Schema({}),
                errors={"base": "receipt_not_found"},
            )

        errors: dict[str, str] = {}
        if user_input is not None:
            if not bool(user_input.get("confirm", False)):
                return await self.async_step_pause_receipt_list()
            try:
                removed = await self._get_receipt_storage().async_remove(receipt_id)
            except (HomeAssistantError, OSError, ValueError):
                errors["base"] = "receipt_delete_failed"
            else:
                if removed is None:
                    errors["base"] = "receipt_not_found"
                else:
                    self._selected_receipt_id = None
                    self._selected_receipt_url = None
                    return await self.async_step_pause_receipts()

        return self.async_show_form(
            step_id="pause_receipt_delete",
            data_schema=vol.Schema(
                {
                    vol.Required("confirm", default=False): selector.BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders={
                "filename": str(
                    receipt.get("original_filename")
                    or receipt.get("filename")
                    or "—"
                ),
                "date": str(receipt.get("display_date") or "—"),
                "title": str(receipt.get("display_title") or "—"),
            },
        )

    async def async_step_receipt_open(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Open the signed receipt URL using a Home Assistant external step."""

        if not self._selected_receipt_url:
            if (
                self._receipt_target_type == RECEIPT_TARGET_PAUSE
                and self._selected_pause_id
            ):
                return await self.async_step_pause_receipt_list()
            return await self.async_step_receipt_list()

        return self.async_external_step(
            step_id="receipt_open",
            url=self._selected_receipt_url,
        )

    @staticmethod
    def _format_receipt_processing_status(
        receipt: dict[str, Any],
        ui_text: dict[str, str],
    ) -> str:
        """Return one compact translated OCR/parser status label."""

        ocr_status = str(
            receipt.get("ocr_status") or "not_started"
        ).lower()
        parse_status = str(
            receipt.get("parse_status") or ""
        ).lower()

        if ocr_status == "failed":
            return f"⚠ {ui_text['receipt_status_failed']}"
        if ocr_status == "running":
            return f"⏳ {ui_text['receipt_status_running']}"
        if ocr_status != "completed":
            return f"⬜ {ui_text['receipt_status_unread']}"
        if bool(receipt.get("parser_confirmed", False)):
            return f"✔ {ui_text['receipt_status_values_applied']}"
        if parse_status == "parsed":
            profile = str(
                receipt.get("parser_profile")
                or ui_text["profile"]
            )
            return (
                f"🧾 {ui_text['receipt_status_values_detected']} · "
                f"{profile}"
            )
        if parse_status == "no_match":
            return f"✅ {ui_text['receipt_status_no_profile']}"
        return f"✅ {ui_text['receipt_status_ocr_completed']}"


    def _get_ocr_client(self) -> FordTriplogOCRClient:
        """Return a configured client for the external OCR service."""

        if not bool(self._options.get(CONF_OCR_ENABLED, False)):
            raise HomeAssistantError("OCR is not enabled")

        return FordTriplogOCRClient(
            async_get_clientsession(self.hass),
            str(self._options.get(CONF_OCR_URL) or ""),
            str(self._options.get(CONF_OCR_API_KEY) or ""),
            int(self._options.get(CONF_OCR_TIMEOUT, 15)),
        )

    async def async_step_receipt_ocr(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select a stored receipt and run external OCR."""

        errors: dict[str, str] = {}

        if not bool(self._options.get(CONF_OCR_ENABLED, False)):
            return self.async_show_form(
                step_id="receipt_ocr",
                data_schema=vol.Schema({}),
                errors={"base": "ocr_not_configured"},
            )

        try:
            receipts = await self._async_receipt_contexts()
        except (HomeAssistantError, OSError, RuntimeError, ValueError):
            receipts = []
            errors["base"] = "receipt_load_failed"

        options = [
            selector.SelectOptionDict(
                value=str(receipt.get("receipt_id")),
                label=(
                    f"{self._format_receipt_processing_status(receipt, await self._async_get_ui_translations())} · "
                    f"{receipt.get('display_label') or receipt.get('receipt_id')}"
                ),
            )
            for receipt in receipts
            if receipt.get("receipt_id")
        ]

        if not options and not errors:
            errors["base"] = "receipt_none_available"

        if user_input is not None and not errors:
            receipt_id = str(user_input[CONF_RECEIPT_OCR_SELECTION])

            try:
                receipt = await self._get_receipt_storage().async_analyze(
                    receipt_id,
                    self._get_ocr_client(),
                )
            except FordTriplogOCRAuthenticationError:
                _LOGGER.exception(
                    "Receipt OCR authentication failed: receipt_id=%s",
                    receipt_id,
                )
                errors["base"] = "ocr_authentication_failed"
            except FordTriplogOCRConnectionError:
                _LOGGER.exception(
                    "Receipt OCR connection failed: receipt_id=%s",
                    receipt_id,
                )
                errors["base"] = "ocr_connection_failed"
            except FordTriplogOCRResponseError:
                _LOGGER.exception(
                    "Receipt OCR service response failed: receipt_id=%s",
                    receipt_id,
                )
                errors["base"] = "receipt_ocr_response_failed"
            except (HomeAssistantError, OSError, RuntimeError, ValueError):
                _LOGGER.exception(
                    "Receipt OCR or parser processing failed: receipt_id=%s",
                    receipt_id,
                )
                errors["base"] = "receipt_ocr_failed"
            except Exception:
                _LOGGER.exception(
                    "Unexpected receipt OCR or parser error: receipt_id=%s",
                    receipt_id,
                )
                errors["base"] = "receipt_ocr_failed"
            else:
                ocr_result = receipt.get("ocr_result", {})
                if not isinstance(ocr_result, dict):
                    ocr_result = {}

                raw_text = str(ocr_result.get("raw_text") or "").strip()
                display_text = raw_text
                if len(display_text) > 5000:
                    display_text = display_text[:5000] + "\n…"

                confidence = ocr_result.get("confidence")
                confidence_text = "—"
                if isinstance(confidence, (int, float)):
                    confidence_text = f"{float(confidence) * 100:.1f} %"

                elapsed = ocr_result.get("elapsed_seconds")
                elapsed_text = "—"
                if isinstance(elapsed, (int, float)):
                    elapsed_text = f"{float(elapsed):.3f} s"

                source_page = ocr_result.get("source_page")
                page_text = (
                    str(source_page)
                    if source_page is not None
                    else "—"
                )

                document_name = str(
                    receipt.get("original_filename")
                    or receipt.get("filename")
                    or (await self._async_get_ui_translations())["receipt"]
                )

                parser_result = receipt.get("parser_result", {})
                if not isinstance(parser_result, dict):
                    parser_result = {}
                parsed_fields = parser_result.get("fields", {})
                if not isinstance(parsed_fields, dict):
                    parsed_fields = {}

                parser_name = str(
                    parser_result.get("profile_name")
                    or "Kein passendes Profil"
                )
                parser_confidence = parser_result.get("confidence")
                parser_confidence_text = "—"
                if isinstance(parser_confidence, (int, float)):
                    parser_confidence_text = (
                        f"{float(parser_confidence) * 100:.1f} %"
                    )

                self._receipt_ocr_result = {
                    # Current dev21 placeholders.
                    "document": document_name,
                    "engine": str(
                        ocr_result.get("engine") or "—"
                    ),
                    "service_version": str(
                        ocr_result.get("service_version") or "—"
                    ),
                    "elapsed": elapsed_text,
                    "confidence": confidence_text,
                    "page": page_text,
                    "character_count": str(len(raw_text)),
                    "parser_profile": parser_name,
                    "parser_confidence": parser_confidence_text,
                    "parsed_merchant": str(
                        parsed_fields.get("merchant")
                        or parsed_fields.get("provider")
                        or "—"
                    ),
                    "parsed_station": str(
                        parsed_fields.get("station") or "—"
                    ),
                    "parsed_start": str(
                        parsed_fields.get("charging_start") or "—"
                    ),
                    "parsed_end": str(
                        parsed_fields.get("charging_end") or "—"
                    ),
                    "parsed_energy": str(
                        parsed_fields.get("energy_kwh") or "—"
                    ),
                    "parsed_price": str(
                        parsed_fields.get("price_per_kwh") or "—"
                    ),
                    "parsed_total": str(
                        parsed_fields.get("total") or "—"
                    ),
                    "parsed_currency": str(
                        parsed_fields.get("currency") or ""
                    ),
                    "raw_text": display_text or (await self._async_get_ui_translations())["receipt_text_none"],

                    # Backward compatibility for cached dev12/dev19
                    # translations that still expect parser placeholders.
                    "filename": document_name,
                    "merchant": (await self._async_get_ui_translations())["receipt_not_evaluated"],
                    "date": (await self._async_get_ui_translations())["receipt_not_evaluated"],
                    "time": (await self._async_get_ui_translations())["receipt_not_evaluated"],
                    "amount": (await self._async_get_ui_translations())["receipt_not_evaluated"],
                    "currency": "",
                }
                return await self.async_step_receipt_ocr_result()

        schema: dict[Any, Any] = {}
        if options:
            schema[
                vol.Required(
                    CONF_RECEIPT_OCR_SELECTION,
                    default=options[0]["value"],
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        return self.async_show_form(
            step_id="receipt_ocr",
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def async_step_receipt_ocr_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the stored external OCR result."""

        if user_input is not None:
            return await self.async_step_receipt_management()

        return self.async_show_form(
            step_id="receipt_ocr_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._receipt_ocr_result,
        )

    async def async_step_receipt_apply(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select a parsed charge receipt for review and application."""

        errors: dict[str, str] = {}

        try:
            receipts = await self._async_receipt_contexts()
        except (HomeAssistantError, OSError, RuntimeError, ValueError):
            receipts = []
            errors["base"] = "receipt_load_failed"

        candidates = [
            receipt
            for receipt in receipts
            if str(receipt.get("target_type") or "") == RECEIPT_TARGET_CHARGE
            and str(receipt.get("parse_status") or "") == "parsed"
        ]

        options = [
            selector.SelectOptionDict(
                value=str(receipt.get("receipt_id")),
                label=(
                    f"{self._format_receipt_processing_status(receipt, await self._async_get_ui_translations())} · "
                    f"{receipt.get('display_label') or receipt.get('receipt_id')}"
                ),
            )
            for receipt in candidates
            if receipt.get("receipt_id")
        ]

        if not options and not errors:
            errors["base"] = "receipt_no_parsed_charge_receipts"

        if user_input is not None and not errors:
            self._selected_apply_receipt_id = str(
                user_input[CONF_RECEIPT_APPLY_SELECTION]
            )
            return await self.async_step_receipt_apply_edit()

        schema: dict[Any, Any] = {}
        if options:
            schema[
                vol.Required(
                    CONF_RECEIPT_APPLY_SELECTION,
                    default=options[0]["value"],
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        return self.async_show_form(
            step_id="receipt_apply",
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def async_step_receipt_apply_edit(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Review parser values and apply billing data to the charge."""

        receipt_id = self._selected_apply_receipt_id
        if not receipt_id:
            return await self.async_step_receipt_apply()

        errors: dict[str, str] = {}
        receipt = await self._get_receipt_storage().async_get(receipt_id)
        if receipt is None:
            self._selected_apply_receipt_id = None
            return self.async_show_form(
                step_id="receipt_apply_edit",
                data_schema=vol.Schema({}),
                errors={"base": "receipt_not_found"},
            )

        target_id = str(receipt.get("target_id") or "")
        if str(receipt.get("target_type") or "") != RECEIPT_TARGET_CHARGE:
            return self.async_show_form(
                step_id="receipt_apply_edit",
                data_schema=vol.Schema({}),
                errors={"base": "receipt_not_charge"},
            )

        charge = await self._get_charge_manager().async_get_charge(target_id)
        if charge is None:
            return self.async_show_form(
                step_id="receipt_apply_edit",
                data_schema=vol.Schema({}),
                errors={"base": "charge_not_found"},
            )

        parser_result = receipt.get("parser_result", {})
        if not isinstance(parser_result, dict):
            parser_result = {}
        fields = parser_result.get("fields", {})
        if not isinstance(fields, dict):
            fields = {}

        parsed_energy = fields.get("energy_kwh")
        parsed_total = (
            fields.get("amount_payable")
            if fields.get("amount_payable") is not None
            else fields.get("total")
        )
        parsed_currency = str(fields.get("currency") or "CHF").upper()

        default_energy = (
            float(parsed_energy)
            if isinstance(parsed_energy, (int, float))
            else float(getattr(charge, "energy_billed_kwh", None) or 0.0)
        )
        # Preview the configured vehicle/zone tariff instead of reusing a stale
        # finalized total when OCR did not detect a payable amount.
        calculated_total = None
        if not isinstance(parsed_total, (int, float)):
            from copy import copy

            preview = copy(charge)
            preview.begin_manual_cost_edit()
            preview.energy_billed_kwh = default_energy
            preview.energy_billed_source = "receipt"
            preview.cost_source = "none"
            preview.cost_total = None
            preview.energy_cost = None
            preview.session_fee = None
            preview.time_fee = None
            preview.blocking_fee = None
            preview.parking_fee = None
            preview.other_cost = None
            self._get_charge_manager().cost_calculator.recalculate(preview)
            if preview.cost_total is not None:
                calculated_total = round(float(preview.cost_total), 4)
        default_total = (
            float(parsed_total)
            if isinstance(parsed_total, (int, float))
            else calculated_total
        )

        if user_input is not None:
            energy_billed = float(
                user_input.get(CONF_RECEIPT_APPLY_ENERGY, 0.0)
            )
            entered_total = user_input.get(CONF_RECEIPT_APPLY_TOTAL)
            total_cost = float(entered_total) if entered_total is not None else None
            # If the user left the tariff preview unchanged, a changed energy
            # value must trigger a fresh calculation, not store the preview as
            # a manually entered total.
            explicit_total = total_cost is not None and (
                isinstance(parsed_total, (int, float))
                or calculated_total is None
                or abs(total_cost - calculated_total) > 0.00005
            )
            currency = str(
                user_input.get(CONF_RECEIPT_APPLY_CURRENCY) or "CHF"
            ).upper()

            try:
                if explicit_total:
                    result = await self._get_charge_manager().async_set_cost(
                        target_id,
                        currency=currency,
                        cost_total=None,
                        energy_billed_kwh=energy_billed,
                        energy_cost=total_cost,
                        session_fee=0.0,
                        time_fee=0.0,
                        blocking_fee=0.0,
                        parking_fee=0.0,
                        other_cost=0.0,
                        energy_billed_source="receipt",
                        cost_source="ocr",
                    )
                else:
                    result = (
                        await self._get_charge_manager().async_set_billed_energy(
                            target_id,
                            energy_billed_kwh=energy_billed,
                            energy_billed_source="receipt",
                            replace_ocr_total=True,
                        )
                    )
            except (HomeAssistantError, OSError, RuntimeError, ValueError):
                _LOGGER.exception(
                    "Unable to apply parsed receipt values: receipt_id=%s "
                    "charge_id=%s",
                    receipt_id,
                    target_id,
                )
                errors["base"] = "receipt_apply_failed"
            else:
                if not result.updated:
                    errors["base"] = "receipt_apply_failed"
                else:
                    saved_charge = result.charge
                    saved_total = float(
                        getattr(saved_charge, "cost_total", None) or 0.0
                    )
                    saved_currency = str(
                        getattr(saved_charge, "currency", None)
                        or currency
                    ).upper()

                    await self._get_receipt_storage().async_mark_applied(
                        receipt_id,
                        charge_id=target_id,
                        applied_values={
                            "energy_billed_kwh": energy_billed,
                            "cost_total": saved_total,
                            "currency": saved_currency,
                        },
                    )
                    self._receipt_apply_result = {
                        "charge_id": target_id,
                        "document": str(
                            receipt.get("original_filename")
                            or receipt.get("filename")
                            or receipt_id
                        ),
                        "energy": f"{energy_billed:.3f}",
                        "total": f"{saved_total:.2f}",
                        "currency": saved_currency,
                        "profile": str(
                            parser_result.get("profile_name") or "—"
                        ),
                    }
                    self._selected_apply_receipt_id = None
                    if self._selected_charge_id and self._selected_receipt_id:
                        return await self.async_step_charge_receipt_detail()
                    return await self.async_step_receipt_apply_result()

        placeholders = {
            "charge_id": target_id,
            "charge_label": await self._format_charge_label(charge),
            "profile": str(parser_result.get("profile_name") or "—"),
            "parsed_station": str(fields.get("station") or "—"),
            "parsed_start": str(fields.get("charging_start") or "—"),
            "parsed_end": str(fields.get("charging_end") or "—"),
            "current_energy": self._format_optional_number(
                getattr(charge, "energy_billed_kwh", None),
                3,
            ),
            "parsed_energy": self._format_optional_number(parsed_energy, 3),
            "current_total": self._format_optional_number(
                getattr(charge, "cost_total", None),
                2,
            ),
            "parsed_total": self._format_optional_number(parsed_total, 2),
            "currency": parsed_currency,
        }

        return self.async_show_form(
            step_id="receipt_apply_edit",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_RECEIPT_APPLY_ENERGY,
                        default=default_energy,
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=1000,
                            step=0.001,
                            unit_of_measurement="kWh",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_RECEIPT_APPLY_TOTAL,
                        **({"default": default_total} if default_total is not None else {}),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=100000,
                            step=0.01,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_RECEIPT_APPLY_CURRENCY,
                        default=parsed_currency,
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.TEXT,
                        )
                    ),
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_receipt_apply_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show applied receipt values."""

        if user_input is not None:
            return await self.async_step_receipt_management()

        return self.async_show_form(
            step_id="receipt_apply_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._receipt_apply_result,
        )

    async def async_step_receipt_delete(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select and permanently remove one receipt."""

        errors: dict[str, str] = {}
        try:
            receipts = await self._async_receipt_contexts()
        except (HomeAssistantError, OSError, ValueError):
            receipts = []
            errors["base"] = "receipt_load_failed"

        options = [
            selector.SelectOptionDict(
                value=str(receipt.get("receipt_id")),
                label=str(receipt.get("display_label") or receipt.get("receipt_id")),
            )
            for receipt in receipts
            if receipt.get("receipt_id")
        ]
        if not options and not errors:
            errors["base"] = "receipt_none_available"

        if user_input is not None and not errors:
            receipt_id = str(user_input[CONF_RECEIPT_SELECTION])
            try:
                removed = await self._get_receipt_storage().async_remove(receipt_id)
            except (HomeAssistantError, OSError, ValueError):
                errors["base"] = "receipt_delete_failed"
            else:
                if removed is None:
                    errors["base"] = "receipt_not_found"
                else:
                    self._receipt_result = {
                        "filename": str(removed.get("original_filename") or removed.get("filename") or ""),
                        "target_id": "",
                    }
                    return await self.async_step_receipt_result()

        schema: dict[Any, Any] = {}
        if options:
            schema[
                vol.Required(
                    CONF_RECEIPT_SELECTION,
                    default=options[0]["value"],
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )

        return self.async_show_form(
            step_id="receipt_delete",
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def async_step_receipt_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show receipt operation result."""

        if user_input is not None:
            if self._selected_charge_id:
                return await self.async_step_charge_detail()
            return await self.async_step_receipt_management()
        self._receipt_result.setdefault(
            "status",
            (await self._async_get_ui_translations())["operation_completed"],
        )
        return self.async_show_form(
            step_id="receipt_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._receipt_result,
        )

    def _get_journey_rebuilder(self):
        """Return the Journey rebuilder for this config entry."""

        runtime_data = self._get_context_runtime_data()

        rebuilder = runtime_data.get("journey_rebuilder")

        if rebuilder is None:
            raise HomeAssistantError(
                "Journey rebuilder is not initialized"
            )

        return rebuilder

    def _get_route_rebuilder(self) -> FordTriplogRouteRebuilder:
        """Return an OSRM route rebuilder for the current options."""

        runtime_data = self._get_context_runtime_data()

        route_storage = runtime_data.get("route_storage")
        if route_storage is None:
            raise HomeAssistantError(
                "Route storage is not initialized"
            )

        context_config = self._get_context_config()
        return FordTriplogRouteRebuilder(
            self.hass,
            route_storage,
            osrm_url=str(
                context_config.get(
                    CONF_OSRM_URL,
                    DEFAULT_OSRM_URL,
                )
                or ""
            ),
            radius_meters=float(
                context_config.get(
                    CONF_OSRM_MATCH_RADIUS,
                    DEFAULT_OSRM_MATCH_RADIUS,
                )
            ),
        )

    @staticmethod
    def _journey_date_schema(
        *,
        include_confirmation: bool = False,
    ) -> vol.Schema:
        """Build the optional Journey date-range schema."""

        fields: dict[Any, Any] = {
            vol.Optional("start_date"): selector.DateSelector(),
            vol.Optional("end_date"): selector.DateSelector(),
        }

        if include_confirmation:
            fields[
                vol.Required(
                    "confirm",
                    default=False,
                )
            ] = selector.BooleanSelector()

        return vol.Schema(fields)

    async def async_step_journey_management(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show Journey maintenance actions."""

        return self.async_show_menu(
            step_id="journey_management",
            menu_options=[
                "journey_update",
                "journey_rebuild",
                "journey_delete",
                "init",
            ],
        )

    async def async_step_journey_update(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Create missing Journeys in an optional date range."""

        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                result = await self._get_journey_rebuilder().async_update_journeys(
                    start_date=user_input.get("start_date"),
                    end_date=user_input.get("end_date"),
                )
            except (HomeAssistantError, ValueError):
                errors["base"] = "journey_operation_failed"
            else:
                self._journey_result = self._format_journey_result(
                    result.to_dict()
                )
                return await self.async_step_journey_result()

        return self.async_show_form(
            step_id="journey_update",
            data_schema=self._journey_date_schema(),
            errors=errors,
        )

    async def async_step_journey_rebuild(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Rebuild Journeys in an optional date range."""

        errors: dict[str, str] = {}

        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "journey_confirmation_required"
            else:
                rebuilder = self._get_journey_rebuilder()

                if rebuilder.is_running:
                    errors["base"] = "journey_operation_busy"
                else:
                    start_date = user_input.get("start_date")
                    end_date = user_input.get("end_date")

                    async def _run_rebuild_background() -> None:
                        try:
                            result = await rebuilder.async_rebuild_journeys(
                                start_date=start_date,
                                end_date=end_date,
                            )
                        except Exception:  # noqa: BLE001
                            _LOGGER.exception(
                                "Journey rebuild from options flow failed in background"
                            )
                            return

                        _LOGGER.info(
                            "Journey rebuild from options flow completed in background: %s",
                            result.to_dict(),
                        )

                    self.hass.async_create_task(_run_rebuild_background())
                    _LOGGER.info(
                        "Journey rebuild started in background from options flow: "
                        "start_date=%s end_date=%s",
                        start_date,
                        end_date,
                    )
                    return await self.async_step_init()

        return self.async_show_form(
            step_id="journey_rebuild",
            data_schema=self._journey_date_schema(
                include_confirmation=True
            ),
            errors=errors,
        )

    async def async_step_journey_delete(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Delete Journeys in an optional date range."""

        errors: dict[str, str] = {}

        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "journey_confirmation_required"
            else:
                try:
                    result = await self._get_journey_rebuilder().async_delete_journeys(
                        start_date=user_input.get("start_date"),
                        end_date=user_input.get("end_date"),
                    )
                except (HomeAssistantError, ValueError):
                    errors["base"] = "journey_operation_failed"
                else:
                    self._journey_result = self._format_journey_result(
                        result.to_dict()
                    )
                    return await self.async_step_journey_result()

        return self.async_show_form(
            step_id="journey_delete",
            data_schema=self._journey_date_schema(
                include_confirmation=True
            ),
            errors=errors,
        )

    async def async_step_journey_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show a Journey maintenance result."""

        if user_input is not None:
            return await self.async_step_journey_management()

        return self.async_show_form(
            step_id="journey_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._journey_result,
        )

    @staticmethod
    def _format_journey_result(
        result: dict[str, Any],
    ) -> dict[str, str]:
        """Format result values for translation placeholders."""

        affected_dates = result.get("affected_dates") or []

        return {
            "mode": str(result.get("mode") or ""),
            "start_date": str(result.get("start_date") or "—"),
            "end_date": str(result.get("end_date") or "—"),
            "source_trips": str(result.get("source_trips", 0)),
            "source_charges": str(result.get("source_charges", 0)),
            "processed_records": str(result.get("processed_records", 0)),
            "journeys_created": str(result.get("journeys_created", 0)),
            "journeys_deleted": str(result.get("journeys_deleted", 0)),
            "source_files_skipped": str(
                result.get(
                    "source_files_skipped",
                    result.get("skipped_records", 0),
                )
            ),
            "affected_dates": ", ".join(affected_dates) or "—",
        }


    def _get_trip_repairs(self):
        """Repairs for the vehicle shown in the options (trip maintenance)."""
        from .repairs import TripRepairs

        runtime_data = self._get_context_runtime_data()
        if runtime_data.get("coordinator") is None:
            raise HomeAssistantError("Vehicle is not loaded")
        return TripRepairs(self.hass, runtime_data)

    @staticmethod
    def _optional_date(value: Any):
        if not value:
            return None
        return value if isinstance(value, date) else date.fromisoformat(str(value))

    async def async_step_trip_management(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show trip maintenance actions."""

        return self.async_show_menu(
            step_id="trip_management",
            menu_options=["trip_recalculate", "trip_delete", "init"],
        )

    async def async_step_trip_recalculate(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Recalculate trip energy and consumption with a battery capacity."""

        errors: dict[str, str] = {}
        runtime_data = self._get_context_runtime_data()
        coordinator = runtime_data.get("coordinator")
        capacity = float(getattr(coordinator, "battery_capacity", 0) or 0) or None

        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "trip_confirmation_required"
            else:
                start = self._optional_date(user_input.get("start_date"))
                end = self._optional_date(user_input.get("end_date"))
                if start and end and end < start:
                    errors["base"] = "trip_invalid_range"
                else:
                    try:
                        result = await self._get_trip_repairs().async_recalculate_trips(
                            start, end, float(user_input["battery_capacity_kwh"]),
                        )
                    except (HomeAssistantError, ValueError):
                        errors["base"] = "trip_operation_failed"
                    else:
                        self._trip_result = self._format_trip_result(result, start, end)
                        return await self.async_step_trip_result()

        fields: dict[Any, Any] = {
            vol.Optional("start_date"): selector.DateSelector(),
            vol.Optional("end_date"): selector.DateSelector(),
            vol.Required("battery_capacity_kwh", default=capacity or 77.0): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=250, step=0.1, unit_of_measurement="kWh",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required("confirm", default=False): selector.BooleanSelector(),
        }
        return self.async_show_form(
            step_id="trip_recalculate",
            data_schema=vol.Schema(fields),
            errors=errors,
        )

    async def async_step_trip_delete(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Delete trips in a date range."""

        errors: dict[str, str] = {}

        if user_input is not None:
            start = self._optional_date(user_input.get("start_date"))
            end = self._optional_date(user_input.get("end_date"))
            if not user_input.get("confirm"):
                errors["base"] = "trip_confirmation_required"
            elif start is None or end is None:
                errors["base"] = "trip_range_required"
            elif end < start:
                errors["base"] = "trip_invalid_range"
            else:
                try:
                    result = await self._get_trip_repairs().async_delete_trips(start, end)
                except (HomeAssistantError, ValueError):
                    errors["base"] = "trip_operation_failed"
                else:
                    self._trip_result = self._format_trip_result(result, start, end)
                    return await self.async_step_trip_result()

        fields: dict[Any, Any] = {
            vol.Required("start_date"): selector.DateSelector(),
            vol.Required("end_date"): selector.DateSelector(),
            vol.Required("confirm", default=False): selector.BooleanSelector(),
        }
        return self.async_show_form(
            step_id="trip_delete",
            data_schema=vol.Schema(fields),
            errors=errors,
        )

    async def async_step_trip_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show a trip maintenance result."""

        if user_input is not None:
            return await self.async_step_trip_management()

        return self.async_show_form(
            step_id="trip_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._trip_result,
        )

    @staticmethod
    def _format_trip_result(result: dict[str, Any], start, end) -> dict[str, str]:
        return {
            "trips": str(result.get("trips", 0)),
            "start_date": start.isoformat() if start else "—",
            "end_date": end.isoformat() if end else "—",
        }

    async def async_step_route_management(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show route/OSRM maintenance actions."""

        return self.async_show_menu(
            step_id="route_management",
            menu_options=[
                "route_rebuild_last",
                "route_rebuild_raw",
                "route_rebuild_all",
                "init",
            ],
        )

    async def _async_route_rebuild_step(
        self,
        *,
        step_id: str,
        mode: str,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Run one confirmed route rebuild maintenance action."""

        errors: dict[str, str] = {}

        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "route_rebuild_confirmation_required"
            else:
                try:
                    result = await self._get_route_rebuilder().async_rebuild(
                        mode  # type: ignore[arg-type]
                    )
                except ValueError as err:
                    if "OSRM is not configured" in str(err):
                        errors["base"] = "route_osrm_not_configured"
                    else:
                        errors["base"] = "route_rebuild_failed"
                except HomeAssistantError:
                    errors["base"] = "route_rebuild_failed"
                else:
                    self._route_result = {
                        key: str(value)
                        for key, value in result.to_dict().items()
                    }
                    self._route_result["last_trip_id"] = (
                        self._route_result.get("last_trip_id") or "—"
                    )
                    return await self.async_step_route_rebuild_result()

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "confirm",
                        default=False,
                    ): selector.BooleanSelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_route_rebuild_last(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Re-run OSRM matching for the latest completed route."""

        return await self._async_route_rebuild_step(
            step_id="route_rebuild_last",
            mode="last",
            user_input=user_input,
        )

    async def async_step_route_rebuild_raw(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Re-run OSRM matching for raw/unmatched routes."""

        return await self._async_route_rebuild_step(
            step_id="route_rebuild_raw",
            mode="raw",
            user_input=user_input,
        )

    async def async_step_route_rebuild_all(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Re-run OSRM matching for all completed routes."""

        return await self._async_route_rebuild_step(
            step_id="route_rebuild_all",
            mode="all",
            user_input=user_input,
        )

    async def async_step_route_rebuild_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show route rebuild result."""

        if user_input is not None:
            return await self.async_step_route_management()

        return self.async_show_form(
            step_id="route_rebuild_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._route_result,
        )

    async def _format_export_period(
        self,
        start_date: Any,
        end_date: Any,
    ) -> str:
        """Return one localized export period label."""

        ui_text = await self._async_get_ui_translations()

        start = str(start_date or "").strip()
        end = str(end_date or "").strip()

        if not start and not end:
            return ui_text["export_all_data"]
        if start and not end:
            return ui_text["export_from"].format(date=start)
        if end and not start:
            return ui_text["export_until"].format(date=end)

        return ui_text["export_range"].format(
            start=start,
            end=end,
        )


    def _get_trip_storage(self):
        """Return Ford Triplog storage for this config entry."""

        runtime_data = self._get_context_runtime_data()

        storage = runtime_data.get("storage")

        if storage is None:
            coordinator = runtime_data.get("coordinator")
            storage = getattr(coordinator, "storage", None)

        if storage is None:
            raise HomeAssistantError(
                "Ford Triplog storage is not initialized"
            )

        return storage

    def _get_export_journey_storage(self):
        """Return Journey storage for this config entry."""

        runtime_data = self._get_context_runtime_data()

        storage = runtime_data.get("journey_storage")
        if storage is None:
            raise HomeAssistantError(
                "Journey storage is not initialized"
            )

        return storage

    def _get_export_charge_manager(self):
        """Return Charge Manager for this config entry."""

        runtime_data = self._get_context_runtime_data()

        manager = runtime_data.get("charge_manager")
        if manager is None:
            raise HomeAssistantError(
                "Charge Manager is not initialized"
            )

        return manager

    def _get_export_battery_capacity(self) -> float | None:
        """Return configured usable battery capacity for driving exports."""

        runtime_data = self._get_context_runtime_data()
        coordinator = runtime_data.get("coordinator")
        value = getattr(coordinator, "battery_capacity", None)
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None


    async def async_step_export(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show export navigation."""

        return self.async_show_menu(
            step_id="export",
            menu_options=[
                "export_trips",
                "export_routes",
                "export_journeys",
                "export_charges",
                "export_charging_monthly",
                "export_driving_monthly",
                "init",
            ],
        )

    async def async_step_export_routes(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose which kind of stored route to export."""
        if user_input is not None:
            self._route_export_scope = user_input["scope"]
            return await self.async_step_export_routes_select()
        return self.async_show_form(
            step_id="export_routes",
            data_schema=vol.Schema({
                vol.Required("scope", default="day"): vol.In({
                    "trip": "Trip", "journey": "Journey", "day": "Day"
                }),
            }),
        )

    async def async_step_export_routes_select(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Select an existing route, Journey or day; never require manual IDs."""
        from .route_export import _valid_coordinates

        scope = getattr(self, "_route_export_scope", "day")
        errors: dict[str, str] = {}
        choices: dict[str, str] = {}
        route_storage = None
        journey_storage = None
        try:
            runtime = self._get_context_runtime_data()
            route_storage = runtime.get("route_storage")
            if route_storage is None:
                raise HomeAssistantError("Route storage is not initialized")
            all_routes = await route_storage.async_list_routes()
            valid_routes = [r for r in all_routes if _valid_coordinates(r, "raw")[0] or _valid_coordinates(r, "osrm")[0]]
            route_by_id = {str(r.get("trip_id")): r for r in valid_routes if r.get("trip_id") is not None}
            if scope == "trip":
                for route in reversed(valid_routes):
                    trip_id = str(route.get("trip_id") or "")
                    if not trip_id:
                        continue
                    stamp = route_storage._route_timestamp(route)
                    when = dt_util.as_local(stamp).strftime("%d.%m.%Y %H:%M") if stamp and stamp.tzinfo else str(stamp or "")
                    points = len(route.get("points") or [])
                    choices[trip_id] = f"{when} | {points} GPS-Punkte | {trip_id}"
            elif scope == "day":
                days: dict[str, int] = {}
                for route in valid_routes:
                    local_date = route_storage._route_local_date(route)
                    if local_date is not None:
                        key = local_date.isoformat()
                        days[key] = days.get(key, 0) + 1
                for key in sorted(days, reverse=True):
                    choices[key] = f"{key[8:10]}.{key[5:7]}.{key[:4]} | {days[key]} Routen"
            else:
                journey_storage = self._get_export_journey_storage()
                journeys = await journey_storage.get_all_journeys()
                for item in journeys:
                    data = item.to_dict() if hasattr(item, "to_dict") else item
                    if not isinstance(data, dict):
                        continue
                    journey_id = str(data.get("journey_id") or "")
                    ids = data.get("trip_ids") or []
                    if not journey_id or not isinstance(ids, (list, tuple)):
                        continue
                    available = sum(str(tid) in route_by_id for tid in ids)
                    if available:
                        day = str(data.get("date") or data.get("start_time") or "")[:10]
                        choices[journey_id] = f"{day} | {available}/{len(ids)} Routen | {journey_id}"
                choices = dict(reversed(list(choices.items())))
        except (HomeAssistantError, OSError, RuntimeError, ValueError, KeyError, TypeError):
            _LOGGER.exception("Failed to list stored routes for export")
            errors["base"] = "export_failed"

        if user_input is not None and not errors:
            identifier = str(user_input["identifier"])
            if identifier not in choices:
                errors["base"] = "export_failed"
            else:
                try:
                    exporter = FordTriplogExporter(self.hass, self._get_trip_storage())
                    result = await exporter.async_export_routes(
                        route_storage,
                        scope=scope,
                        identifier=identifier,
                        format=user_input["format"],
                        geometry=user_input["geometry"],
                        journey_storage=journey_storage or self._get_export_journey_storage(),
                    )
                    filename = result["filename"]
                    signed_path = async_sign_path(self.hass, f"/api/ford_triplog/exports/{filename}", timedelta(minutes=10), use_content_user=True)
                    try:
                        base_url = get_url(self.hass, allow_internal=True, allow_external=True, allow_cloud=True, allow_ip=True, prefer_external=True).rstrip("/")
                        self._selected_export_url = f"{base_url}{signed_path}"
                    except NoURLAvailableError:
                        self._selected_export_url = signed_path
                    self._export_kind = "routes"
                    self._export_result = {
                        "record_count": str(result["record_count"]),
                        "record_type": "Routes",
                        "filename": filename,
                        "path": str(result["path"]),
                        "period": choices[identifier],
                    }
                    return await self.async_step_export_result()
                except (HomeAssistantError, OSError, RuntimeError, ValueError, KeyError):
                    _LOGGER.exception("Route export failed")
                    errors["base"] = "export_failed"

        return self.async_show_form(
            step_id="export_routes_select",
            data_schema=vol.Schema({
                vol.Required("identifier"): vol.In(choices) if choices else vol.In({"": "Keine gespeicherten Routen vorhanden"}),
                vol.Required("format", default="gpx"): vol.In({"gpx": "GPX", "geojson": "GeoJSON"}),
                vol.Required("geometry", default="raw"): vol.In({"raw": "Original GPS", "osrm": "OSRM (Fallback: Original GPS)"}),
            }),
            errors=errors,
        )

    async def async_step_export_trips(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Export archived Trips to CSV."""

        errors: dict[str, str] = {}

        if user_input is not None:
            start_date = user_input.get(CONF_EXPORT_START_DATE)
            end_date = user_input.get(CONF_EXPORT_END_DATE)

            if (
                start_date is not None
                and end_date is not None
                and start_date > end_date
            ):
                errors["base"] = "export_invalid_date_range"
            else:
                try:
                    exporter = FordTriplogExporter(
                        self.hass,
                        self._get_trip_storage(),
                    )
                    result = await exporter.async_export_trips(
                        start_date=start_date,
                        end_date=end_date,
                    )
                except (
                    HomeAssistantError,
                    OSError,
                    RuntimeError,
                    ValueError,
                ):
                    _LOGGER.exception("Trip CSV export failed")
                    errors["base"] = "export_failed"
                else:
                    filename = str(
                        result.get("filename") or ""
                    )
                    export_path = (
                        f"/api/ford_triplog/exports/{filename}"
                    )
                    signed_path = async_sign_path(
                        self.hass,
                        export_path,
                        timedelta(minutes=10),
                        use_content_user=True,
                    )
                    try:
                        base_url = get_url(
                            self.hass,
                            allow_internal=True,
                            allow_external=True,
                            allow_cloud=True,
                            allow_ip=True,
                            prefer_external=True,
                        ).rstrip("/")
                        self._selected_export_url = (
                            f"{base_url}{signed_path}"
                        )
                    except NoURLAvailableError:
                        self._selected_export_url = signed_path

                    self._export_kind = "trips"
                    self._export_result = {
                        "record_count": str(
                            result.get("record_count", 0)
                        ),
                        "record_type": "Trips",
                        "filename": filename,
                        "path": str(
                            result.get("path") or ""
                        ),
                        "period": await self._format_export_period(
                            result.get("start_date"),
                            result.get("end_date"),
                        ),
                    }
                    return await self.async_step_export_result()

        return self.async_show_form(
            step_id="export_trips",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_EXPORT_START_DATE
                    ): selector.DateSelector(),
                    vol.Optional(
                        CONF_EXPORT_END_DATE
                    ): selector.DateSelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_export_journeys(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Export archived Journeys to CSV."""

        errors: dict[str, str] = {}

        if user_input is not None:
            start_date = user_input.get(CONF_EXPORT_START_DATE)
            end_date = user_input.get(CONF_EXPORT_END_DATE)

            if (
                start_date is not None
                and end_date is not None
                and start_date > end_date
            ):
                errors["base"] = "export_invalid_date_range"
            else:
                try:
                    exporter = FordTriplogExporter(
                        self.hass,
                        self._get_trip_storage(),
                    )
                    result = await exporter.async_export_journeys(
                        self._get_export_journey_storage(),
                        start_date=start_date,
                        end_date=end_date,
                    )
                except (
                    HomeAssistantError,
                    OSError,
                    RuntimeError,
                    ValueError,
                ):
                    _LOGGER.exception("Journey CSV export failed")
                    errors["base"] = "export_failed"
                else:
                    filename = str(
                        result.get("filename") or ""
                    )
                    export_path = (
                        f"/api/ford_triplog/exports/{filename}"
                    )
                    signed_path = async_sign_path(
                        self.hass,
                        export_path,
                        timedelta(minutes=10),
                        use_content_user=True,
                    )
                    try:
                        base_url = get_url(
                            self.hass,
                            allow_internal=True,
                            allow_external=True,
                            allow_cloud=True,
                            allow_ip=True,
                            prefer_external=True,
                        ).rstrip("/")
                        self._selected_export_url = (
                            f"{base_url}{signed_path}"
                        )
                    except NoURLAvailableError:
                        self._selected_export_url = signed_path

                    self._export_kind = "journeys"
                    self._export_result = {
                        "record_count": str(
                            result.get("record_count", 0)
                        ),
                        "filename": filename,
                        "path": str(
                            result.get("path") or ""
                        ),
                        "period": await self._format_export_period(
                            result.get("start_date"),
                            result.get("end_date"),
                        ),
                        "record_type": "Journeys",
                    }
                    return await self.async_step_export_result()

        return self.async_show_form(
            step_id="export_journeys",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_EXPORT_START_DATE
                    ): selector.DateSelector(),
                    vol.Optional(
                        CONF_EXPORT_END_DATE
                    ): selector.DateSelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_export_charges(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Export archived charging sessions to CSV."""

        errors: dict[str, str] = {}

        if user_input is not None:
            start_date = user_input.get(CONF_EXPORT_START_DATE)
            end_date = user_input.get(CONF_EXPORT_END_DATE)

            if (
                start_date is not None
                and end_date is not None
                and start_date > end_date
            ):
                errors["base"] = "export_invalid_date_range"
            else:
                try:
                    exporter = FordTriplogExporter(
                        self.hass,
                        self._get_trip_storage(),
                    )
                    result = await exporter.async_export_charges(
                        self._get_export_charge_manager(),
                        start_date=start_date,
                        end_date=end_date,
                    )
                except (
                    HomeAssistantError,
                    OSError,
                    RuntimeError,
                    ValueError,
                ):
                    _LOGGER.exception("Charge CSV export failed")
                    errors["base"] = "export_failed"
                else:
                    filename = str(
                        result.get("filename") or ""
                    )
                    export_path = (
                        f"/api/ford_triplog/exports/{filename}"
                    )
                    signed_path = async_sign_path(
                        self.hass,
                        export_path,
                        timedelta(minutes=10),
                        use_content_user=True,
                    )
                    try:
                        base_url = get_url(
                            self.hass,
                            allow_internal=True,
                            allow_external=True,
                            allow_cloud=True,
                            allow_ip=True,
                            prefer_external=True,
                        ).rstrip("/")
                        self._selected_export_url = (
                            f"{base_url}{signed_path}"
                        )
                    except NoURLAvailableError:
                        self._selected_export_url = signed_path

                    self._export_kind = "charges"
                    self._export_result = {
                        "record_count": str(
                            result.get("record_count", 0)
                        ),
                        "filename": filename,
                        "path": str(
                            result.get("path") or ""
                        ),
                        "period": await self._format_export_period(
                            result.get("start_date"),
                            result.get("end_date"),
                        ),
                        "record_type": "Charges",
                    }
                    return await self.async_step_export_result()

        return self.async_show_form(
            step_id="export_charges",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_EXPORT_START_DATE
                    ): selector.DateSelector(),
                    vol.Optional(
                        CONF_EXPORT_END_DATE
                    ): selector.DateSelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_export_charging_monthly(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Export complete charging history aggregated by calendar month."""

        try:
            exporter = FordTriplogExporter(
                self.hass,
                self._get_trip_storage(),
            )
            result = await exporter.async_export_monthly_charging_statistics(
                self._get_export_charge_manager()
            )
        except (
            HomeAssistantError,
            OSError,
            RuntimeError,
            ValueError,
        ):
            _LOGGER.exception("Monthly charging statistics CSV export failed")
            return self.async_abort(reason="export_failed")

        filename = str(result.get("filename") or "")
        export_path = f"/api/ford_triplog/exports/{filename}"
        signed_path = async_sign_path(
            self.hass,
            export_path,
            timedelta(minutes=10),
            use_content_user=True,
        )
        try:
            base_url = get_url(
                self.hass,
                allow_internal=True,
                allow_external=True,
                allow_cloud=True,
                allow_ip=True,
                prefer_external=True,
            ).rstrip("/")
            self._selected_export_url = f"{base_url}{signed_path}"
        except NoURLAvailableError:
            self._selected_export_url = signed_path

        self._export_kind = "charging_monthly"
        self._export_result = {
            "record_count": str(result.get("record_count", 0)),
            "filename": filename,
            "path": str(result.get("path") or ""),
            "period": await self._format_export_period(
                result.get("start_date"),
                result.get("end_date"),
            ),
            "record_type": "Months",
        }
        return await self.async_step_export_result()

    async def async_step_export_driving_monthly(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Export complete driving history aggregated by calendar month."""

        try:
            exporter = FordTriplogExporter(
                self.hass,
                self._get_trip_storage(),
            )
            result = await exporter.async_export_monthly_driving_statistics(
                self._get_export_journey_storage(),
                battery_capacity_kwh=self._get_export_battery_capacity(),
            )
        except (
            HomeAssistantError,
            OSError,
            RuntimeError,
            ValueError,
        ):
            _LOGGER.exception("Monthly driving statistics CSV export failed")
            return self.async_abort(reason="export_failed")

        filename = str(result.get("filename") or "")
        export_path = f"/api/ford_triplog/exports/{filename}"
        signed_path = async_sign_path(
            self.hass,
            export_path,
            timedelta(minutes=10),
            use_content_user=True,
        )
        try:
            base_url = get_url(
                self.hass,
                allow_internal=True,
                allow_external=True,
                allow_cloud=True,
                allow_ip=True,
                prefer_external=True,
            ).rstrip("/")
            self._selected_export_url = f"{base_url}{signed_path}"
        except NoURLAvailableError:
            self._selected_export_url = signed_path

        self._export_kind = "driving_monthly"
        self._export_result = {
            "record_count": str(result.get("record_count", 0)),
            "filename": filename,
            "path": str(result.get("path") or ""),
            "period": await self._format_export_period(
                result.get("start_date"),
                result.get("end_date"),
            ),
            "record_type": "Months",
        }
        return await self.async_step_export_result()


    async def async_step_export_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show CSV export result and download action."""

        return self.async_show_menu(
            step_id="export_result",
            menu_options=[
                "export_download",
                "export",
            ],
            description_placeholders=self._export_result,
        )

    async def async_step_export_download(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Open the signed CSV download URL."""

        if not self._selected_export_url:
            return await self.async_step_export()

        return self.async_external_step(
            step_id="export_download",
            url=self._selected_export_url,
        )


    async def async_step_settings(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show settings navigation."""

        vehicle_id = self._ensure_vehicle_context_id()
        return self.async_show_menu(
            step_id="settings",
            menu_options=[
                "general_settings",
                "home_tariff_settings",
                "vehicle_settings",
                "vehicle_sensors",
                "route_tracker_settings",
                "osrm_settings",
                "ocr_settings",
                "parser_profiles",
                "init",
            ],
            description_placeholders={
                "vehicle_name": self._context_vehicle_name(),
                "vehicle_id": str(vehicle_id),
            },
        )

    async def async_step_vehicle_settings(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Configure the selected vehicle display name and identity."""

        context_entry = self._get_context_config_entry()
        context_config = self._get_context_config()
        identity = async_detect_vehicle_identity(
            self.hass,
            context_config,
        )
        runtime_data = self._get_context_runtime_data()
        vehicle = runtime_data.get("vehicle") or {}
        vehicle_id = int(
            context_config.get(CONF_VEHICLE_ID)
            or runtime_data.get("vehicle_id")
            or vehicle.get("vehicle_id")
            or self._ensure_vehicle_context_id()
        )
        vin = str(vehicle.get("vin") or identity.vin or "—")
        source = str(identity.source or "—")
        detected_name = str(
            identity.name
            or identity.model
            or vehicle.get("name")
            or "—"
        )

        if user_input is not None:
            updated_options = dict(context_entry.options)
            updated_options[CONF_VEHICLE_NAME] = str(
                user_input.get(CONF_VEHICLE_NAME) or ""
            ).strip()

            self.hass.config_entries.async_update_entry(
                context_entry,
                options=updated_options,
            )
            return await self.async_step_settings()

        current_name = str(
            context_config.get(CONF_VEHICLE_NAME)
            or vehicle.get("name")
            or identity.name
            or identity.model
            or f"Vehicle {vehicle_id}"
        )

        return self.async_show_form(
            step_id="vehicle_settings",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_VEHICLE_NAME,
                        default=current_name,
                    ): selector.TextSelector()
                }
            ),
            description_placeholders={
                "vehicle_id": str(vehicle_id),
                "vin": vin,
                "source": source,
                "detected_name": detected_name,
            },
        )


    async def async_step_vehicle_sensors(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Configure vehicle source entities."""

        errors: dict[str, str] = {}
        context_entry = self._get_context_config_entry()
        context_config = self._get_context_config()
        if user_input is not None:
            if _contains_ford_triplog_input(
                self.hass,
                user_input,
                (
                    CONF_IGNITION,
                    CONF_ODOMETER,
                    CONF_TRACKER,
                    CONF_SOC,
                    CONF_CHARGING,
                    CONF_LAST_CHARGE,
                ),
            ):
                errors["base"] = "ford_triplog_entity_not_allowed"
            else:
                updated_options = dict(context_entry.options)
                updated_options.update(user_input)
                updated_options[CONF_OUTSIDE_TEMPERATURE_OPEN_METEO] = bool(
                    user_input.get(CONF_OUTSIDE_TEMPERATURE_OPEN_METEO)
                )

                # Optional vehicle sources must explicitly override values from
                # config_entry.data as well. Storing None makes it possible to
                # disable a source that was selected during initial setup.
                for key in (
                    CONF_SOC, CONF_CHARGING, CONF_LAST_CHARGE,
                    CONF_OUTSIDE_TEMPERATURE,
                ):
                    updated_options[key] = user_input.get(key)

                self.hass.config_entries.async_update_entry(
                    context_entry,
                    options=updated_options,
                )
                return await self.async_step_settings()
        blocked_sensors = _ford_triplog_entities(self.hass, {"sensor"})
        blocked_trackers = _ford_triplog_entities(self.hass, {"device_tracker"})

        return self.async_show_form(
            step_id="vehicle_sensors",
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_IGNITION): selector.EntitySelector(
                            selector.EntitySelectorConfig(domain="sensor", exclude_entities=blocked_sensors)
                        ),
                        vol.Required(CONF_ODOMETER): selector.EntitySelector(
                            selector.EntitySelectorConfig(domain="sensor", exclude_entities=blocked_sensors)
                        ),
                        vol.Required(CONF_TRACKER): selector.EntitySelector(
                            selector.EntitySelectorConfig(
                                domain="device_tracker",
                                exclude_entities=blocked_trackers,
                            )
                        ),
                        vol.Optional(CONF_SOC): selector.EntitySelector(
                            selector.EntitySelectorConfig(domain="sensor", exclude_entities=blocked_sensors)
                        ),
                        vol.Optional(CONF_CHARGING): selector.EntitySelector(
                            selector.EntitySelectorConfig(domain="sensor", exclude_entities=blocked_sensors)
                        ),
                        vol.Optional(CONF_LAST_CHARGE): selector.EntitySelector(
                            selector.EntitySelectorConfig(domain="sensor", exclude_entities=blocked_sensors)
                        ),
                        vol.Optional(CONF_OUTSIDE_TEMPERATURE): selector.EntitySelector(
                            selector.EntitySelectorConfig(
                                domain=["sensor", "weather"],
                                exclude_entities=blocked_sensors,
                            )
                        ),
                        vol.Optional(
                            CONF_OUTSIDE_TEMPERATURE_OPEN_METEO,
                            default=bool(
                                context_config.get(CONF_OUTSIDE_TEMPERATURE_OPEN_METEO)
                            ),
                        ): selector.BooleanSelector(),
                    }
                ),
                context_config,
            ),
        )


    async def async_step_osrm_settings(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Configure and test the optional local OSRM service."""

        errors: dict[str, str] = {}
        context_entry = self._get_context_config_entry()
        context_config = self._get_context_config()

        if user_input is not None:
            enabled = bool(
                user_input.get(
                    CONF_OSRM_ENABLED,
                    DEFAULT_OSRM_ENABLED,
                )
            )
            url = str(
                user_input.get(CONF_OSRM_URL) or ""
            ).strip().rstrip("/")
            radius = float(
                user_input.get(
                    CONF_OSRM_MATCH_RADIUS,
                    DEFAULT_OSRM_MATCH_RADIUS,
                )
            )
            minimum_distance = float(
                user_input.get(
                    CONF_OSRM_MIN_TRIP_DISTANCE_KM,
                    DEFAULT_OSRM_MIN_TRIP_DISTANCE_KM,
                )
            )

            if enabled:
                try:
                    client = FordTriplogOSRMClient(
                        self.hass,
                        url,
                        radius_meters=radius,
                    )
                    result = await client.async_test_connection()
                except ValueError:
                    errors["base"] = "osrm_invalid_url"
                except FordTriplogOSRMConnectionError:
                    errors["base"] = "osrm_connection_failed"
                except FordTriplogOSRMResponseError:
                    errors["base"] = "osrm_invalid_response"
                else:
                    updated_options = dict(
                        context_entry.options
                    )
                    updated_options.update(
                        {
                            CONF_OSRM_ENABLED: True,
                            CONF_OSRM_URL: client.base_url,
                            CONF_OSRM_MATCH_RADIUS: radius,
                            CONF_OSRM_MIN_TRIP_DISTANCE_KM: minimum_distance,
                        }
                    )
                    self.hass.config_entries.async_update_entry(
                        context_entry,
                        options=updated_options,
                    )
                    self._osrm_connection_result = {
                        "status": "OK",
                        "url": client.base_url,
                        "radius": f"{radius:g}",
                        "road": str(result.get("name") or "—"),
                        "distance": (
                            f"{float(result['distance_m']):.1f}"
                            if result.get("distance_m") is not None
                            else "—"
                        ),
                    }
                    return await self.async_step_osrm_connection_result()
            else:
                updated_options = dict(
                    context_entry.options
                )
                updated_options.update(
                    {
                        CONF_OSRM_ENABLED: False,
                        CONF_OSRM_URL: url,
                        CONF_OSRM_MATCH_RADIUS: radius,
                        CONF_OSRM_MIN_TRIP_DISTANCE_KM: minimum_distance,
                    }
                )
                self.hass.config_entries.async_update_entry(
                    context_entry,
                    options=updated_options,
                )
                self._osrm_connection_result = {
                    "status": "Disabled",
                    "url": url or "—",
                    "radius": f"{radius:g}",
                    "road": "—",
                    "distance": "—",
                }
                return await self.async_step_osrm_connection_result()

        current_enabled = bool(
            context_config.get(
                CONF_OSRM_ENABLED,
                DEFAULT_OSRM_ENABLED,
            )
        )
        current_url = str(
            context_config.get(
                CONF_OSRM_URL,
                DEFAULT_OSRM_URL,
            )
        )
        current_radius = float(
            context_config.get(
                CONF_OSRM_MATCH_RADIUS,
                DEFAULT_OSRM_MATCH_RADIUS,
            )
        )
        current_minimum_distance = float(
            context_config.get(
                CONF_OSRM_MIN_TRIP_DISTANCE_KM,
                DEFAULT_OSRM_MIN_TRIP_DISTANCE_KM,
            )
        )

        return self.async_show_form(
            step_id="osrm_settings",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_OSRM_ENABLED,
                        default=current_enabled,
                    ): selector.BooleanSelector(),
                    vol.Required(
                        CONF_OSRM_URL,
                        default=current_url,
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(
                            type=selector.TextSelectorType.URL,
                        )
                    ),
                    vol.Required(
                        CONF_OSRM_MATCH_RADIUS,
                        default=current_radius,
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1,
                            max=100,
                            step=1,
                            unit_of_measurement="m",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_OSRM_MIN_TRIP_DISTANCE_KM,
                        default=current_minimum_distance,
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=100,
                            step=0.5,
                            unit_of_measurement="km",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_osrm_connection_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the local OSRM connection result."""

        if user_input is not None:
            return await self.async_step_settings()

        return self.async_show_form(
            step_id="osrm_connection_result",
            data_schema=vol.Schema({}),
            description_placeholders=self._osrm_connection_result,
        )


    async def async_step_route_tracker_settings(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Configure the optional Route Tracker and select its source type."""

        context_entry = self._get_context_config_entry()
        context_config = self._get_context_config()
        current_enabled = bool(
            context_config.get(CONF_ROUTE_TRACKER_ENABLED, False)
        )
        current_source_type = str(
            context_config.get(
                CONF_ROUTE_SOURCE_TYPE,
                ROUTE_SOURCE_ABRP,
            )
            or ROUTE_SOURCE_ABRP
        )

        if user_input is not None:
            enabled = bool(
                user_input.get(CONF_ROUTE_TRACKER_ENABLED, False)
            )
            source_type = str(
                user_input.get(
                    CONF_ROUTE_SOURCE_TYPE,
                    ROUTE_SOURCE_ABRP,
                )
            )

            self._route_tracker_draft = {
                CONF_ROUTE_TRACKER_ENABLED: enabled,
                CONF_ROUTE_SOURCE_TYPE: source_type,
            }

            if not enabled:
                updated_options = dict(context_entry.options)
                updated_options.update(self._route_tracker_draft)

                self.hass.config_entries.async_update_entry(
                    context_entry,
                    options=updated_options,
                )
                self._route_tracker_draft = {}

                return await self.async_step_settings()

            return await self.async_step_route_tracker_source()

        return self.async_show_form(
            step_id="route_tracker_settings",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_ROUTE_TRACKER_ENABLED,
                        default=current_enabled,
                    ): selector.BooleanSelector(),
                    vol.Required(
                        CONF_ROUTE_SOURCE_TYPE,
                        default=current_source_type,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=ROUTE_SOURCE_ABRP,
                                    label="ABRP",
                                ),
                                selector.SelectOptionDict(
                                    value=ROUTE_SOURCE_HA_GEOCODED,
                                    label=(
                                        "Home Assistant Companion App "
                                        "(Geocoded Location)"
                                    ),
                                ),
                                selector.SelectOptionDict(
                                    value=ROUTE_SOURCE_HA_DEVICE_TRACKER,
                                    label="Home Assistant Device Tracker (GPS)",
                                ),
                            ],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
        )

    async def async_step_route_tracker_source(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Configure entities for the selected Route Tracker source."""

        context_entry = self._get_context_config_entry()
        context_config = self._get_context_config()

        if not self._route_tracker_draft:
            self._route_tracker_draft = {
                CONF_ROUTE_TRACKER_ENABLED: bool(
                    context_config.get(
                        CONF_ROUTE_TRACKER_ENABLED,
                        False,
                    )
                ),
                CONF_ROUTE_SOURCE_TYPE: str(
                    context_config.get(
                        CONF_ROUTE_SOURCE_TYPE,
                        ROUTE_SOURCE_ABRP,
                    )
                    or ROUTE_SOURCE_ABRP
                ),
            }

        source_type = str(
            self._route_tracker_draft.get(
                CONF_ROUTE_SOURCE_TYPE,
                ROUTE_SOURCE_ABRP,
            )
        )

        errors: dict[str, str] = {}
        if user_input is not None:
            if source_type == ROUTE_SOURCE_HA_GEOCODED:
                route_keys = (CONF_ROUTE_GEOCODED_ENTITY,)
            elif source_type == ROUTE_SOURCE_HA_DEVICE_TRACKER:
                route_keys = (CONF_ROUTE_DEVICE_TRACKER_ENTITY, CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY)
            else:
                route_keys = (
                    CONF_ROUTE_LATITUDE_ENTITY,
                    CONF_ROUTE_LONGITUDE_ENTITY,
                )
            if (
                source_type == ROUTE_SOURCE_HA_DEVICE_TRACKER
                and user_input.get(CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY) == user_input[CONF_ROUTE_DEVICE_TRACKER_ENTITY]
            ):
                errors["base"] = "duplicate_route_tracker"
            elif _contains_ford_triplog_input(self.hass, user_input, route_keys):
                errors["base"] = "ford_triplog_entity_not_allowed"
            else:
                updated_options = dict(context_entry.options)
                updated_options.update(self._route_tracker_draft)

                if source_type == ROUTE_SOURCE_ABRP:
                    updated_options[CONF_ROUTE_LATITUDE_ENTITY] = user_input[
                        CONF_ROUTE_LATITUDE_ENTITY
                    ]
                    updated_options[CONF_ROUTE_LONGITUDE_ENTITY] = user_input[
                        CONF_ROUTE_LONGITUDE_ENTITY
                    ]
                    updated_options.pop(CONF_ROUTE_GEOCODED_ENTITY, None)
                    updated_options.pop(CONF_ROUTE_DEVICE_TRACKER_ENTITY, None)

                elif source_type == ROUTE_SOURCE_HA_GEOCODED:
                    updated_options[CONF_ROUTE_GEOCODED_ENTITY] = user_input[
                        CONF_ROUTE_GEOCODED_ENTITY
                    ]
                    updated_options.pop(CONF_ROUTE_LATITUDE_ENTITY, None)
                    updated_options.pop(CONF_ROUTE_LONGITUDE_ENTITY, None)
                    updated_options.pop(CONF_ROUTE_DEVICE_TRACKER_ENTITY, None)

                elif source_type == ROUTE_SOURCE_HA_DEVICE_TRACKER:
                    updated_options[CONF_ROUTE_DEVICE_TRACKER_ENTITY] = user_input[
                        CONF_ROUTE_DEVICE_TRACKER_ENTITY
                    ]
                    updated_options.pop(CONF_ROUTE_LATITUDE_ENTITY, None)
                    updated_options.pop(CONF_ROUTE_LONGITUDE_ENTITY, None)
                    updated_options.pop(CONF_ROUTE_GEOCODED_ENTITY, None)

                updated_options[CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY] = (
                    user_input.get(CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY)
                    if source_type == ROUTE_SOURCE_HA_DEVICE_TRACKER else None
                )
                self.hass.config_entries.async_update_entry(
                    context_entry,
                    options=updated_options,
                )
                self._route_tracker_draft = {}

                return await self.async_step_settings()
        blocked_sensors = _ford_triplog_entities(self.hass, {"sensor"})
        blocked_trackers = _ford_triplog_entities(self.hass, {"device_tracker"})

        if source_type == ROUTE_SOURCE_HA_GEOCODED:
            schema = vol.Schema(
                {
                    vol.Required(
                        CONF_ROUTE_GEOCODED_ENTITY,
                        default=context_config.get(
                            CONF_ROUTE_GEOCODED_ENTITY,
                        ),
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain="sensor",
                            exclude_entities=blocked_sensors,
                        )
                    ),
                }
            )
        elif source_type == ROUTE_SOURCE_HA_DEVICE_TRACKER:
            schema = vol.Schema(
                {
                    vol.Required(
                        CONF_ROUTE_DEVICE_TRACKER_ENTITY,
                        default=context_config.get(
                            CONF_ROUTE_DEVICE_TRACKER_ENTITY,
                        ),
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain="device_tracker",
                            exclude_entities=blocked_trackers,
                        )
                    ),
                    vol.Optional(
                        CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY,
                        description={"suggested_value": context_config.get(CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY)},
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain="device_tracker",
                            exclude_entities=blocked_trackers,
                        )
                    ),
                }
            )
        else:
            schema = vol.Schema(
                {
                    vol.Required(
                        CONF_ROUTE_LATITUDE_ENTITY,
                        default=context_config.get(
                            CONF_ROUTE_LATITUDE_ENTITY,
                        ),
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain="sensor",
                            exclude_entities=blocked_sensors,
                        )
                    ),
                    vol.Required(
                        CONF_ROUTE_LONGITUDE_ENTITY,
                        default=context_config.get(
                            CONF_ROUTE_LONGITUDE_ENTITY,
                        ),
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain="sensor",
                            exclude_entities=blocked_sensors,
                        )
                    ),
                }
            )

        return self.async_show_form(
            step_id="route_tracker_source",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "source_type": source_type,
            },
        )


    @staticmethod
    def _normalize_home_tariff_month_day(
        value: Any,
        *,
        expected_year: int | None = None,
    ) -> str:
        """Normalize a user-entered tariff date to MM-DD.

        Accept the compact UI format (DD.MM), a full German date
        (DD.MM.YYYY) and ISO dates (YYYY-MM-DD).  The latter two are useful
        when users paste values directly from tariff sheets.
        """

        text = str(value or "").strip()
        if not text:
            raise ValueError("empty tariff date")

        parsed = None
        for fmt in ("%d.%m", "%d.%m.", "%d.%m.%Y", "%Y-%m-%d", "%d/%m", "%d/%m/%Y"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue

        if parsed is None:
            raise ValueError("invalid tariff date")

        # strptime uses 1900 for formats without a year.  Only validate an
        # embedded year against the separate year field.
        has_year = bool(re.search(r"\d{4}", text))
        if has_year and expected_year is not None and parsed.year != expected_year:
            raise ValueError("tariff date year does not match selected year")

        return f"{parsed.month:02d}-{parsed.day:02d}"

    @staticmethod
    def _home_tariff_month_day_label(value: str) -> str:
        """Format MM-DD as DD.MM."""

        try:
            month, day = str(value).split("-", 1)
            return f"{int(day):02d}.{int(month):02d}."
        except (TypeError, ValueError):
            return str(value or "—")

    async def _async_ensure_home_tariff_periods(self) -> list[dict[str, Any]]:
        """Load SQLite home tariffs for the selected vehicle."""

        if self._home_tariff_periods_cache is not None:
            return [dict(item) for item in self._home_tariff_periods_cache]

        if self._home_tariff_storage is None:
            self._home_tariff_storage = FordTriplogHomeTariffStorage(self.hass)
            await self._home_tariff_storage.async_setup()

        self._home_tariff_periods_cache = await self._home_tariff_storage.async_load(self._ensure_vehicle_context_id())
        return [dict(item) for item in self._home_tariff_periods_cache]

    def _home_tariff_periods(self) -> list[dict[str, Any]]:
        """Return the selected vehicle home tariff periods."""

        return [dict(item) for item in (self._home_tariff_periods_cache or [])]

    def _home_tariff_currency(self) -> str:
        """Return configured home tariff currency."""

        periods = self._home_tariff_periods()
        if periods:
            currency = str(periods[0].get("currency") or "").strip().upper()
            if currency:
                return currency

        entry = self._get_context_config_entry()
        config = {**entry.data, **entry.options}
        return str(
            config.get(CONF_HOME_TARIFF_CURRENCY, "CHF") or "CHF"
        ).strip().upper()

    def _home_tariff_table(
        self,
        translations: dict[str, str],
    ) -> str:
        """Return a compact Markdown table for the options description."""

        periods = self._home_tariff_periods()
        if not periods:
            return "—"

        lines = [
            "| {year} | {valid_from} | {valid_to} | {tariff} |".format(
                year=translations["year"],
                valid_from=translations["valid_from"],
                valid_to=translations["valid_to"],
                tariff=translations["tariff"],
            ),
            "|---:|:---:|:---:|---:|",
        ]
        for period in periods:
            lines.append(
                "| {year} | {valid_from} | {valid_to} | {price:.4f} {currency}/kWh |".format(
                    year=int(period["year"]),
                    valid_from=self._home_tariff_month_day_label(
                        str(period["valid_from"])
                    ),
                    valid_to=self._home_tariff_month_day_label(
                        str(period["valid_to"])
                    ),
                    price=float(period["price_per_kwh"]),
                    currency=str(period.get("currency") or self._home_tariff_currency()),
                )
            )
        return "\n".join(lines)

    def _home_tariff_period_label(
        self,
        period: dict[str, Any],
    ) -> str:
        """Return one tariff-period selection label."""

        currency = str(period.get("currency") or self._home_tariff_currency())
        return (
            f"{int(period['year'])} | "
            f"{self._home_tariff_month_day_label(str(period['valid_from']))}–"
            f"{self._home_tariff_month_day_label(str(period['valid_to']))} | "
            f"{float(period['price_per_kwh']):.4f} {currency}/kWh"
        )

    async def _async_get_home_tariff_translations(
        self,
    ) -> dict[str, str]:
        """Load labels used by the dynamic tariff table and selectors."""

        if self._home_tariff_translations is not None:
            return self._home_tariff_translations

        translations = await async_get_translations(
            self.hass,
            self.hass.config.language,
            "common",
            {DOMAIN},
        )
        defaults = {
            "year": "Year",
            "valid_from": "From",
            "valid_to": "To",
            "tariff": "Tariff",
            "save": "Save",
            "delete": "Delete",
            "back": "← Back",
        }
        self._home_tariff_translations = {
            key: translations.get(
                f"component.{DOMAIN}.common.home_tariff_{key}",
                default,
            )
            for key, default in defaults.items()
        }
        return self._home_tariff_translations

    async def async_step_home_tariff_settings(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Open the zone-based tariff management (legacy tariffs remain stored)."""
        return await self.async_step_zone_tariff_settings()

    async def _async_zone_tariff_text(self) -> dict[str, str]:
        """Load the labels used by the charging-zone tariff screens (#130)."""

        cached = getattr(self, "_zone_tariff_translations", None)
        if cached is not None:
            return cached
        translations = await async_get_translations(
            self.hass, self.hass.config.language, "common", {DOMAIN},
        )
        defaults = {
            "back_to_settings": "← Back to settings",
            "not_configured": "Not configured",
            "fixed_price": "Fixed price: {price} {currency}/kWh",
            "dynamic_summary": "Dynamic: {sensor} · {interval} min",
            "energy_summary": "Energy: {sensor} ({mode})",
            "no_sensor": "no sensor",
            "seasonal_summary": "Seasonal: {count} tariff period(s)",
            "current_price": "current {price} {currency}/kWh",
            "col_location": "Charging location",
            "col_vehicle": "Vehicle",
            "col_tariff": "Tariff",
            "col_from": "From",
            "col_to": "To",
            "stored_periods": "Stored tariff periods",
            "no_seasonal_periods": "No seasonal tariff periods stored yet.",
            "price_sensor_summary": "Price sensor: {sensor} · {interval} min",
            "energy_sensor_summary": "Energy sensor: {sensor}",
            "meter_type_summary": "Meter type: {mode}",
            "not_selected": "not selected",
            "no_tariff": "No tariff configured yet.",
            "vehicle_id": "Vehicle ID {vehicle_id}",
            "mode_fixed": "Fixed price",
            "mode_seasonal": "Seasonal tariffs",
            "mode_dynamic": "Dynamic",
            "meter_auto": "Detect automatically",
            "meter_session": "Session counter (restarts with each charge)",
            "meter_total": "Total counter (continuous)",
            "add_period": "Add tariff period",
            "back": "Back",
            "no_periods": "No tariff periods stored yet.",
        }
        text = {
            key: translations.get(f"component.{DOMAIN}.common.zone_tariff_{key}", default)
            for key, default in defaults.items()
        }
        self._zone_tariff_translations = text
        return text

    async def async_step_zone_tariff_settings(self, user_input=None) -> ConfigFlowResult:
        """Configure independent tariff modes for Home Assistant charging zones.

        Step 1 only: no charging-cost calculation changes.
        """
        store = ZoneTariffStorage(self.hass)
        await store.async_setup()
        zones = sorted(
            (state.entity_id, state.attributes.get("friendly_name", state.entity_id))
            for state in self.hass.states.async_all("zone")
        )
        if not zones:
            return self.async_abort(reason="no_zones")
        text = await self._async_zone_tariff_text()
        options = [selector.SelectOptionDict(value=key, label=str(label)) for key, label in zones]
        options.append(selector.SelectOptionDict(value="__back_to_settings__", label=text["back_to_settings"]))
        overview_rows = []
        vehicles = self._vehicle_context_options()
        for zone_id, zone_name in zones:
            for vehicle in vehicles:
                vehicle_id = int(vehicle["value"])
                config = await store.async_load_vehicle(vehicle_id, zone_id)
                if not config:
                    details = text["not_configured"]
                elif config["mode"] == "fixed":
                    details = text["fixed_price"].format(
                        price=f"{config['price_per_kwh']:.4f}", currency=config["currency"],
                    )
                elif config["mode"] == "dynamic":
                    details = text["dynamic_summary"].format(
                        sensor=config.get("price_sensor") or text["no_sensor"],
                        interval=config["interval_minutes"],
                    )
                    if config.get("energy_sensor"):
                        details += " · " + text["energy_summary"].format(
                            sensor=config["energy_sensor"],
                            mode=text["meter_" + (config.get("energy_meter_mode") or "auto")],
                        )
                else:
                    periods = await store.async_load_vehicle_periods(vehicle_id, zone_id)
                    details = text["seasonal_summary"].format(count=len(periods))
                    if periods:
                        from datetime import date
                        today = date.today().isoformat()
                        active = next((period for period in periods if period['valid_from'] <= today <= period['valid_to']), None)
                        if active:
                            details += " · " + text["current_price"].format(
                                price=f"{active['price_per_kwh']:.4f}", currency=active["currency"],
                            )
                overview_rows.append(f"| {zone_name} | {vehicle['label']} | {details} |")
        overview = (
            f"| {text['col_location']} | {text['col_vehicle']} | {text['col_tariff']} |\n|---|---|---|\n"
            + "\n".join(overview_rows)
        )
        if user_input is not None:
            if user_input["zone_id"] == "__back_to_settings__":
                return await self.async_step_settings()
            self._zone_tariff_selected = user_input["zone_id"]
            return await self.async_step_zone_tariff_vehicle()
        return self.async_show_form(
            step_id="zone_tariff_settings",
            description_placeholders={"zone_overview": overview},
            data_schema=vol.Schema({
                vol.Required("zone_id"): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.DROPDOWN)
                )
            }),
        )

    async def async_step_zone_tariff_vehicle(self, user_input=None) -> ConfigFlowResult:
        """Choose vehicle within the selected HA zone."""
        if user_input is not None:
            self._zone_tariff_vehicle_id = int(user_input["vehicle_id"])
            return await self.async_step_zone_tariff_edit()
        return self.async_show_form(
            step_id="zone_tariff_vehicle",
            data_schema=vol.Schema({vol.Required("vehicle_id"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=self._vehicle_context_options()))}),
        )

    async def async_step_zone_tariff_edit(self, user_input=None) -> ConfigFlowResult:
        """Select tariff mode first; only relevant fields appear in subsequent forms."""
        zone_id = getattr(self, "_zone_tariff_selected", None)
        if not zone_id or not zone_id.startswith("zone.") or self.hass.states.get(zone_id) is None:
            return await self.async_step_zone_tariff_settings()
        store = ZoneTariffStorage(self.hass)
        await store.async_setup()
        current = await store.async_load_vehicle(self._zone_tariff_vehicle_id, zone_id) or {}
        if user_input is not None:
            self._zone_tariff_mode = user_input["tariff_mode"]
            if self._zone_tariff_mode == "seasonal":
                await store.async_save_vehicle(vehicle_id=self._zone_tariff_vehicle_id, zone_id=zone_id, mode="seasonal", currency=current.get("currency") or await self._async_default_currency())
                return await self.async_step_zone_seasonal_menu()
            return await self.async_step_zone_tariff_values()
        text = await self._async_zone_tariff_text()
        periods = await store.async_load_vehicle_periods(self._zone_tariff_vehicle_id, zone_id) if current.get("mode") == "seasonal" else []
        if periods:
            rows = [
                f"| {p['valid_from']} | {p['valid_to']} | {p['price_per_kwh']:.4f} {p['currency']}/kWh |"
                for p in periods
            ]
            tariff_details = (
                f"**{text['stored_periods']}**\n\n"
                f"| {text['col_from']} | {text['col_to']} | {text['col_tariff']} |\n|---|---|---|\n"
                + "\n".join(rows)
            )
        elif current.get("mode") == "seasonal":
            tariff_details = text["no_seasonal_periods"]
        elif current.get("mode") == "fixed":
            tariff_details = text["fixed_price"].format(
                price=f"{float(current.get('price_per_kwh') or 0):.4f}",
                currency=current.get("currency") or await self._async_default_currency(),
            )
        elif current.get("mode") == "dynamic":
            tariff_details = text["price_sensor_summary"].format(
                sensor=current.get("price_sensor") or text["not_selected"],
                interval=current.get("interval_minutes", 15),
            )
            tariff_details += " · " + text["energy_sensor_summary"].format(
                sensor=current.get("energy_sensor") or text["not_selected"],
            )
            if current.get("energy_sensor"):
                tariff_details += " · " + text["meter_type_summary"].format(
                    mode=text["meter_" + (current.get("energy_meter_mode") or "auto")],
                )
        else:
            tariff_details = text["no_tariff"]
        zone_label = str(self.hass.states.get(zone_id).attributes.get("friendly_name", zone_id))
        vehicle_label = text["vehicle_id"].format(vehicle_id=self._zone_tariff_vehicle_id)
        return self.async_show_form(
            step_id="zone_tariff_edit",
            description_placeholders={
                "zone_name": f"{zone_label} · {vehicle_label}\n\n{tariff_details}",
            },
            data_schema=vol.Schema({
                vol.Required("tariff_mode", default=current.get("mode", "fixed")):
                    selector.SelectSelector(selector.SelectSelectorConfig(options=[
                        selector.SelectOptionDict(value="fixed", label=text["mode_fixed"]),
                        selector.SelectOptionDict(value="seasonal", label=text["mode_seasonal"]),
                        selector.SelectOptionDict(value="dynamic", label=text["mode_dynamic"]),
                    ]))
            }),
        )

    async def async_step_zone_tariff_values(self, user_input=None) -> ConfigFlowResult:
        """Configure only fields belonging to the selected tariff mode."""
        zone_id = self._zone_tariff_selected
        mode = getattr(self, "_zone_tariff_mode", "fixed")
        store = ZoneTariffStorage(self.hass)
        await store.async_setup()
        current = await store.async_load_vehicle(self._zone_tariff_vehicle_id, zone_id) or {}
        errors = {}
        if user_input is not None:
            try:
                await store.async_save_vehicle(
                    vehicle_id=self._zone_tariff_vehicle_id, zone_id=zone_id, mode=mode,
                    price_per_kwh=user_input.get("price_per_kwh", 0),
                    price_sensor=user_input.get("price_sensor", ""),
                    energy_sensor=user_input.get("energy_sensor"),
                    energy_meter_mode=user_input.get("energy_meter_mode", "auto"),
                    interval_minutes=int(user_input.get("interval_minutes", 15)),
                    currency=user_input["currency"],
                )
            except (ValueError, TypeError):
                errors["base"] = "invalid_tariff"
            else:
                return await self.async_step_zone_tariff_settings()
        values = user_input or current
        text = await self._async_zone_tariff_text()
        schema = {}
        if mode == "fixed":
            schema[vol.Required("price_per_kwh", default=float(values.get("price_per_kwh") or 0))] = vol.All(vol.Coerce(float), vol.Range(min=0))
        else:
            sensor_value = values.get("price_sensor")
            kwargs = {"default": sensor_value} if sensor_value else {}
            schema[vol.Required("price_sensor", **kwargs)] = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
            # Suggested (not defaulted) so clearing an existing selection works.
            energy_value = values.get("energy_sensor")
            energy_kwargs = {"description": {"suggested_value": energy_value}} if energy_value else {}
            schema[vol.Optional("energy_sensor", **energy_kwargs)] = selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            )
            schema[vol.Required("energy_meter_mode", default=values.get("energy_meter_mode") or "auto")] = (
                selector.SelectSelector(selector.SelectSelectorConfig(options=[
                    selector.SelectOptionDict(value="auto", label=text["meter_auto"]),
                    selector.SelectOptionDict(value="session", label=text["meter_session"]),
                    selector.SelectOptionDict(value="total", label=text["meter_total"]),
                ]))
            )
            schema[vol.Required("interval_minutes", default=str(values.get("interval_minutes", 15)))] = selector.SelectSelector(selector.SelectSelectorConfig(options=["5", "15", "30", "60"]))
        currency = values.get("currency") or await self._async_default_currency()
        schema[vol.Required("currency", default=currency)] = self._currency_selector(currency)
        return self.async_show_form(step_id="zone_tariff_values", data_schema=vol.Schema(schema), errors=errors)

    async def async_step_zone_seasonal_menu(self, user_input=None) -> ConfigFlowResult:
        """Manage seasonal tariff periods for the selected charging zone."""
        store = ZoneTariffStorage(self.hass)
        await store.async_setup()
        periods = await store.async_load_vehicle_periods(self._zone_tariff_vehicle_id, self._zone_tariff_selected)
        if user_input is not None:
            action = user_input["action"]
            if action == "add":
                self._zone_period_id = None
                return await self.async_step_zone_seasonal_period()
            if action == "back":
                return await self.async_step_zone_tariff_settings()
            self._zone_period_id = int(action)
            return await self.async_step_zone_seasonal_period()
        text = await self._async_zone_tariff_text()
        options = [
            selector.SelectOptionDict(value="add", label=text["add_period"]),
            *[selector.SelectOptionDict(value=str(p["period_id"]), label=f'{p["valid_from"]} – {p["valid_to"]}: {p["price_per_kwh"]:.4f} {p["currency"]}/kWh') for p in periods],
            selector.SelectOptionDict(value="back", label=text["back"]),
        ]
        overview = (
            f"| {text['col_from']} | {text['col_to']} | {text['col_tariff']} |\n|---|---|---|\n"
            + "\n".join(
                f"| {p['valid_from']} | {p['valid_to']} | {p['price_per_kwh']:.4f} {p['currency']}/kWh |"
                for p in periods
            )
            if periods else text["no_periods"]
        )
        return self.async_show_form(
            step_id="zone_seasonal_menu",
            description_placeholders={"period_overview": overview},
            data_schema=vol.Schema({
                vol.Required("action"): selector.SelectSelector(selector.SelectSelectorConfig(options=options))
            }),
        )

    async def async_step_zone_seasonal_period(self, user_input=None) -> ConfigFlowResult:
        """Add, update or remove one zone-scoped seasonal period."""
        store = ZoneTariffStorage(self.hass)
        await store.async_setup()
        period_id = getattr(self, "_zone_period_id", None)
        current = await store.async_get_vehicle_period(period_id, self._zone_tariff_vehicle_id, self._zone_tariff_selected) if period_id is not None else None
        errors = {}
        if user_input is not None:
            try:
                if user_input.get("delete", False) and period_id is not None:
                    await store.async_delete_vehicle_period(period_id, self._zone_tariff_vehicle_id, self._zone_tariff_selected)
                else:
                    await store.async_save_vehicle_period(
                        vehicle_id=self._zone_tariff_vehicle_id, zone_id=self._zone_tariff_selected, period_id=period_id,
                        valid_from=str(user_input["valid_from"]), valid_to=str(user_input["valid_to"]),
                        price_per_kwh=float(user_input["price_per_kwh"]), currency=user_input["currency"],
                    )
            except (ValueError, TypeError):
                errors["base"] = "invalid_tariff"
            else:
                return await self.async_step_zone_seasonal_menu()
        from datetime import date as _date
        currency = current["currency"] if current else await self._async_default_currency()
        schema = {
            vol.Required("valid_from", default=_date.fromisoformat(current["valid_from"]) if current else _date.today()): selector.DateSelector(),
            vol.Required("valid_to", default=_date.fromisoformat(current["valid_to"]) if current else _date(_date.today().year, 12, 31)): selector.DateSelector(),
            vol.Required("price_per_kwh", default=float(current["price_per_kwh"]) if current else 0.0): vol.All(vol.Coerce(float), vol.Range(min=0)),
            vol.Required("currency", default=currency): self._currency_selector(currency),
        }
        if period_id is not None:
            schema[vol.Optional("delete", default=False)] = selector.BooleanSelector()
        return self.async_show_form(step_id="zone_seasonal_period", data_schema=vol.Schema(schema), errors=errors)

    async def async_step_home_tariff_selection(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select an existing year-based tariff period."""

        await self._async_ensure_home_tariff_periods()

        periods = self._home_tariff_periods()
        translations = await self._async_get_home_tariff_translations()
        if not periods:
            return await self.async_step_home_tariff_settings()

        if user_input is not None:
            selected = str(
                user_input.get(CONF_HOME_TARIFF_SELECTION) or ""
            ).strip()
            if selected == HOME_TARIFF_SELECTION_BACK:
                return await self.async_step_home_tariff_settings()
            try:
                index = int(selected)
            except ValueError:
                index = -1
            if 0 <= index < len(periods):
                self._selected_home_tariff_index = index
                return await self.async_step_home_tariff_edit()

        options = [
            selector.SelectOptionDict(
                value=HOME_TARIFF_SELECTION_BACK,
                label=translations["back"],
            ),
            *[
                selector.SelectOptionDict(
                    value=str(index),
                    label=self._home_tariff_period_label(period),
                )
                for index, period in enumerate(periods)
            ],
        ]

        return self.async_show_form(
            step_id="home_tariff_selection",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_HOME_TARIFF_SELECTION,
                        default=options[0]["value"],
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_home_tariff_add(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Add a year-based home tariff period."""

        self._selected_home_tariff_index = None
        _LOGGER.debug("Opening home tariff add form")
        return await self._async_step_home_tariff_form(
            user_input,
            step_id="home_tariff_add",
        )

    async def async_step_home_tariff_edit(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Edit or delete an existing home tariff period."""

        _LOGGER.debug(
            "Opening home tariff edit form: index=%s",
            self._selected_home_tariff_index,
        )
        return await self._async_step_home_tariff_form(
            user_input,
            step_id="home_tariff_edit",
        )

    async def _async_step_home_tariff_form(
        self,
        user_input: dict[str, Any] | None,
        *,
        step_id: str,
    ) -> ConfigFlowResult:
        """Render and process the global home tariff form."""

        await self._async_ensure_home_tariff_periods()

        periods = self._home_tariff_periods()
        translations = await self._async_get_home_tariff_translations()
        selected: dict[str, Any] | None = None
        if self._selected_home_tariff_index is not None:
            if 0 <= self._selected_home_tariff_index < len(periods):
                selected = periods[self._selected_home_tariff_index]
            else:
                self._selected_home_tariff_index = None

        errors: dict[str, str] = {}

        if user_input is not None:
            action = str(
                user_input.get(CONF_HOME_TARIFF_ACTION)
                or HOME_TARIFF_ACTION_SAVE
            )
            if action == HOME_TARIFF_ACTION_BACK:
                self._selected_home_tariff_index = None
                return await self.async_step_home_tariff_settings()

            if action == HOME_TARIFF_ACTION_DELETE:
                if self._selected_home_tariff_index is not None:
                    deleted = periods[self._selected_home_tariff_index]
                    del periods[self._selected_home_tariff_index]
                    await self._async_save_home_tariff_periods(periods)
                    _LOGGER.info(
                        "Home tariff period deleted: year=%s from=%s to=%s",
                        deleted.get("year"),
                        deleted.get("valid_from"),
                        deleted.get("valid_to"),
                    )
                self._selected_home_tariff_index = None
                return await self.async_step_home_tariff_settings()

            try:
                year = int(str(user_input.get(CONF_HOME_TARIFF_YEAR) or "").strip())
                valid_from = self._normalize_home_tariff_month_day(
                    user_input.get(CONF_HOME_TARIFF_VALID_FROM),
                    expected_year=year,
                )
                valid_to = self._normalize_home_tariff_month_day(
                    user_input.get(CONF_HOME_TARIFF_VALID_TO),
                    expected_year=year,
                )
                raw_price = str(
                    user_input.get(CONF_HOME_TARIFF_PRICE) or ""
                ).strip().replace(",", ".")
                price = max(0.0, float(raw_price))
                start = datetime.strptime(
                    f"{year:04d}-{valid_from}",
                    "%Y-%m-%d",
                ).date()
                end = datetime.strptime(
                    f"{year:04d}-{valid_to}",
                    "%Y-%m-%d",
                ).date()
                if not 2000 <= year <= 2100:
                    errors[CONF_HOME_TARIFF_YEAR] = "invalid_tariff_year"
                if end < start:
                    errors[CONF_HOME_TARIFF_VALID_TO] = "invalid_tariff_range"
            except (TypeError, ValueError):
                errors["base"] = "invalid_tariff_period"

            exact_match_index: int | None = None
            if not errors:
                new_period = {
                    "year": year,
                    "valid_from": valid_from,
                    "valid_to": valid_to,
                    "price_per_kwh": round(price, 6),
                    "currency": self._home_tariff_currency(),
                }

                for index, period in enumerate(periods):
                    if index == self._selected_home_tariff_index:
                        continue
                    if int(period["year"]) != year:
                        continue
                    existing_start = str(period["valid_from"])
                    existing_end = str(period["valid_to"])
                    if valid_from == existing_start and valid_to == existing_end:
                        exact_match_index = index
                        continue
                    if valid_from <= existing_end and valid_to >= existing_start:
                        errors["base"] = "overlapping_tariff_period"
                        break

            if errors:
                _LOGGER.debug(
                    "Home tariff form rejected: step=%s input=%s errors=%s",
                    step_id,
                    {
                        CONF_HOME_TARIFF_YEAR: user_input.get(CONF_HOME_TARIFF_YEAR),
                        CONF_HOME_TARIFF_VALID_FROM: user_input.get(CONF_HOME_TARIFF_VALID_FROM),
                        CONF_HOME_TARIFF_VALID_TO: user_input.get(CONF_HOME_TARIFF_VALID_TO),
                        CONF_HOME_TARIFF_PRICE: user_input.get(CONF_HOME_TARIFF_PRICE),
                    },
                    errors,
                )
            else:
                if self._selected_home_tariff_index is None:
                    if exact_match_index is None:
                        periods.append(new_period)
                    else:
                        periods[exact_match_index] = new_period
                else:
                    periods[self._selected_home_tariff_index] = new_period
                periods.sort(
                    key=lambda item: (
                        int(item["year"]),
                        str(item["valid_from"]),
                        str(item["valid_to"]),
                    )
                )
                await self._async_save_home_tariff_periods(periods)
                _LOGGER.info(
                    "Home tariff period saved: year=%s from=%s to=%s price=%.6f %s/kWh",
                    year,
                    valid_from,
                    valid_to,
                    price,
                    self._home_tariff_currency(),
                )
                self._selected_home_tariff_index = None
                return await self.async_step_home_tariff_settings()

        current_year = dt_util.now().year
        default_year = str(int(selected["year"]) if selected else current_year)
        default_from = (
            self._home_tariff_month_day_label(str(selected["valid_from"])).rstrip(".")
            if selected
            else "01.01"
        )
        default_to = (
            self._home_tariff_month_day_label(str(selected["valid_to"])).rstrip(".")
            if selected
            else "31.12"
        )
        default_price = (
            f"{float(selected['price_per_kwh']):.4f}" if selected else "0.0000"
        )

        action_options = [
            selector.SelectOptionDict(
                value=HOME_TARIFF_ACTION_SAVE,
                label=translations["save"],
            )
        ]
        if selected is not None:
            action_options.append(
                selector.SelectOptionDict(
                    value=HOME_TARIFF_ACTION_DELETE,
                    label=translations["delete"],
                )
            )
        action_options.append(
            selector.SelectOptionDict(
                value=HOME_TARIFF_ACTION_BACK,
                label=translations["back"],
            )
        )

        # Keep the form schema deliberately simple.  Text selectors avoid
        # frontend selector serialization differences between Home Assistant
        # releases while still allowing locale-friendly comma decimal input.
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_HOME_TARIFF_YEAR,
                        default=default_year,
                    ): selector.TextSelector(),
                    vol.Required(
                        CONF_HOME_TARIFF_VALID_FROM,
                        default=default_from,
                    ): selector.TextSelector(),
                    vol.Required(
                        CONF_HOME_TARIFF_VALID_TO,
                        default=default_to,
                    ): selector.TextSelector(),
                    vol.Required(
                        CONF_HOME_TARIFF_PRICE,
                        default=default_price,
                    ): selector.TextSelector(),
                    vol.Required(
                        CONF_HOME_TARIFF_ACTION,
                        default=HOME_TARIFF_ACTION_SAVE,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=action_options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def _async_save_home_tariff_periods(
        self,
        periods: list[dict[str, Any]],
    ) -> None:
        """Store the selected vehicle tariffs and apply them live."""

        if self._home_tariff_storage is None:
            self._home_tariff_storage = FordTriplogHomeTariffStorage(self.hass)
            await self._home_tariff_storage.async_setup()

        saved = await self._home_tariff_storage.async_save(periods, self._ensure_vehicle_context_id())
        self._home_tariff_periods_cache = [dict(item) for item in saved]

        # Update only the selected vehicle. Other vehicles must keep their
        # own tariff periods and charging cost calculators unchanged.
        selected_vehicle_id = self._ensure_vehicle_context_id()
        for _vehicle_id, _entry_id, runtime_data in iter_vehicle_runtimes(self.hass):
            if int(_vehicle_id) != selected_vehicle_id:
                continue
            runtime_config = dict(runtime_data.get("config") or {})
            runtime_config[CONF_HOME_TARIFF_PERIODS] = [dict(item) for item in saved]
            runtime_data["config"] = runtime_config

            coordinator = runtime_data.get("coordinator")
            if coordinator is not None:
                coordinator.config = runtime_config
                coordinator.charging_cost_calculator = (
                    FordTriplogChargingCostCalculator(self.hass, runtime_config)
                )

            charge_manager = runtime_data.get("charge_manager")
            if charge_manager is not None:
                charge_manager.config = dict(runtime_config)
                charge_manager.cost_calculator = (
                    FordTriplogChargingCostCalculator(self.hass, runtime_config)
                )
                await charge_manager.async_recalculate_all_costs()

    async def async_step_home_tariff_legacy_import(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Convert the former fixed summer/winter prices for one year."""

        await self._async_ensure_home_tariff_periods()

        context_entry = self._get_context_config_entry()
        context_config = {**context_entry.data, **context_entry.options}
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                year = int(user_input.get(CONF_HOME_TARIFF_YEAR))
                if not 2000 <= year <= 2100:
                    raise ValueError
                summer = max(
                    0.0,
                    float(context_config.get(CONF_HOME_TARIFF_SUMMER_PRICE, 0.28)),
                )
                winter = max(
                    0.0,
                    float(context_config.get(CONF_HOME_TARIFF_WINTER_PRICE, 0.38)),
                )
            except (TypeError, ValueError):
                errors["base"] = "invalid_tariff_year"
            else:
                periods = [
                    {
                        "year": year,
                        "valid_from": "01-01",
                        "valid_to": "03-31",
                        "price_per_kwh": round(winter, 6),
                        "currency": self._home_tariff_currency(),
                    },
                    {
                        "year": year,
                        "valid_from": "04-01",
                        "valid_to": "09-30",
                        "price_per_kwh": round(summer, 6),
                        "currency": self._home_tariff_currency(),
                    },
                    {
                        "year": year,
                        "valid_from": "10-01",
                        "valid_to": "12-31",
                        "price_per_kwh": round(winter, 6),
                        "currency": self._home_tariff_currency(),
                    },
                ]
                await self._async_save_home_tariff_periods(periods)
                return await self.async_step_home_tariff_settings()

        return self.async_show_form(
            step_id="home_tariff_legacy_import",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_HOME_TARIFF_YEAR,
                        default=dt_util.now().year,
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=2000,
                            max=2100,
                            step=1,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    )
                }
            ),
            errors=errors,
        )


    async def async_step_costs_management(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show all vehicle cost management areas in one submenu."""
        return self.async_show_menu(
            step_id="costs_management",
            menu_options=[
                "financing_management",
                "insurance_management",
                "tax_management",
                "maintenance_management",
                "toll_management",
                "other_cost_management",
                "init",
            ],
            description_placeholders={"vehicle_name": self._context_vehicle_name()},
        )

    async def _async_financing_storage(self) -> FordTriplogVehicleFinancingStorage:
        """Return financing storage for the vehicle locked to this options flow."""
        vehicle_id = self._ensure_vehicle_context_id()
        if self._vehicle_financing_storage is None:
            base_path = Path(self.hass.config.path(".storage", STORAGE_DIR))
            self._vehicle_financing_storage = FordTriplogVehicleFinancingStorage(
                self.hass, base_path, vehicle_id
            )
            await self._vehicle_financing_storage.async_setup()
        return self._vehicle_financing_storage

    async def async_step_financing_management(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage vehicle financing contracts."""
        return self.async_show_menu(
            step_id="financing_management",
            menu_options=[
                "financing_add",
                "financing_edit",
                "financing_documents",
                "financing_delete",
                "costs_management",
            ],
            description_placeholders={"vehicle_name": self._context_vehicle_name()},
        )

    async def async_step_financing_add(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose manual financing entry or document-assisted entry."""
        self._selected_financing_id = None
        self._financing_prefill = {}
        self._financing_document = {}
        return self.async_show_menu(
            step_id="financing_add",
            menu_options=[
                "financing_add_leasing",
                "financing_upload",
                "financing_management",
            ],
        )

    async def async_step_financing_upload(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Upload a financing document and prefill the form from PDF text or OCR."""
        errors: dict[str, str] = {}
        if user_input is not None:
            uploaded_file_id = user_input["financing_file"]
            try:
                with process_uploaded_file(self.hass, uploaded_file_id) as uploaded_path:
                    docs = FordTriplogFinancingDocumentStorage(self.hass)
                    document = await docs.async_import(
                        uploaded_path, original_name=uploaded_path.name
                    )
                self._financing_document = {
                    "document_filename": document["filename"],
                    "document_original_name": document["original_filename"],
                }
                self._financing_prefill = {}
                extracted_text = ""
                is_pdf = str(document["media_type"]).lower() == "application/pdf"

                # Prefer the PDF text layer. This is faster and substantially
                # more accurate than OCR for digitally generated contracts.
                if is_pdf:
                    extracted_text = await self.hass.async_add_executor_job(
                        extract_pdf_text, document["content"]
                    )
                    if extracted_text.strip():
                        self._financing_prefill = extract_financing_fields(extracted_text)
                        _LOGGER.info(
                            "Financing PDF text extracted: document=%s chars=%s fields=%s",
                            document["original_filename"],
                            len(extracted_text),
                            sorted(self._financing_prefill),
                        )
                    else:
                        _LOGGER.info(
                            "Financing PDF has no usable text layer; using OCR fallback: %s",
                            document["original_filename"],
                        )

                # OCR remains the fallback for scanned/image-only PDFs and the
                # primary path for JPG/PNG/WEBP. For scanned PDFs render page 1
                # to PNG first; OCR services generally recognize that more
                # reliably than receiving the PDF container itself.
                if not extracted_text.strip() and bool(self._options.get(CONF_OCR_ENABLED, False)):
                    try:
                        ocr_content = document["content"]
                        ocr_filename = str(document["original_filename"])
                        ocr_media_type = str(document["media_type"])
                        if is_pdf:
                            ocr_content = await self.hass.async_add_executor_job(
                                render_pdf_page_png, document["content"], 0
                            )
                            if ocr_content:
                                ocr_filename = f"{Path(ocr_filename).stem}_page1.png"
                                ocr_media_type = "image/png"
                        ocr = await self._get_ocr_client().async_analyze(
                            filename=ocr_filename,
                            media_type=ocr_media_type,
                            content=ocr_content,
                        )
                        extracted_text = str(ocr.get("raw_text") or "").strip()
                        self._financing_prefill = extract_financing_fields(extracted_text)
                        _LOGGER.info(
                            "Financing OCR fallback completed: document=%s chars=%s fields=%s",
                            document["original_filename"],
                            len(extracted_text),
                            sorted(self._financing_prefill),
                        )
                    except (
                        FordTriplogOCRAuthenticationError,
                        FordTriplogOCRConnectionError,
                        FordTriplogOCRResponseError,
                        ImportError,
                        RuntimeError,
                        ValueError,
                    ):
                        # The document is already safely stored. Recognition is
                        # only a convenience; a failure never blocks manual entry.
                        _LOGGER.exception(
                            "Financing document recognition failed; continuing with manual review"
                        )
                return await self._async_step_leasing_form(None)
            except ValueError as err:
                # HA file_upload removes its temporary file when the upload
                # context is left. A repeated submit can therefore contain the
                # already-consumed upload id. If the document was imported on
                # the previous submit, continue with our persistent copy instead
                # of failing the financing flow.
                if str(err) == "File does not exist" and self._financing_document:
                    _LOGGER.debug(
                        "Financing upload temp file already consumed; using stored document %s",
                        self._financing_document.get("document_filename"),
                    )
                    return await self._async_step_leasing_form(None)
                _LOGGER.exception("Unable to import financing document")
                errors["base"] = "financing_document_import_failed"
            except (HomeAssistantError, OSError):
                _LOGGER.exception("Unable to import financing document")
                errors["base"] = "financing_document_import_failed"

        return self.async_show_form(
            step_id="financing_upload",
            data_schema=vol.Schema({
                vol.Required("financing_file"): selector.FileSelector(
                    selector.FileSelectorConfig(
                        accept=(
                            ".pdf,.jpg,.jpeg,.png,.webp,"
                            "application/pdf,image/jpeg,image/png,image/webp"
                        )
                    )
                )
            }),
            errors=errors,
            description_placeholders={
                "ocr_status": (
                    "OCR aktiviert – erkannte Werte werden vorgeschlagen."
                    if bool(self._options.get(CONF_OCR_ENABLED, False))
                    else "OCR ist deaktiviert – der Vertrag wird gespeichert, die Werte werden manuell erfasst."
                )
            },
        )

    def _default_cost_currency(self) -> str:
        """Use HA's currency only as the default for newly entered vehicle costs.

        Existing records and explicitly recognized document currencies are never
        rewritten when Home Assistant's configured currency changes.
        """
        return str(self.hass.config.currency or "CHF").strip().upper() or "CHF"

    async def async_step_financing_add_leasing(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a leasing contract manually or from document suggestions."""
        self._selected_financing_id = None
        return await self._async_step_leasing_form(user_input)

    async def async_step_financing_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select a financing contract to edit."""
        storage = await self._async_financing_storage()
        contracts = await storage.async_load()
        if not contracts:
            return self.async_abort(reason="no_financing_contracts")
        if user_input is not None:
            self._selected_financing_id = int(user_input["financing_id"])
            return await self._async_step_leasing_form(None)
        options = [
            selector.SelectOptionDict(
                value=str(item["financing_id"]),
                label=f"{item['financing_type'].title()} · {item['start_date']} · {item.get('provider') or '-'}",
            )
            for item in contracts
        ]
        return self.async_show_form(
            step_id="financing_edit",
            data_schema=vol.Schema({
                vol.Required("financing_id"): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=options)
                )
            }),
        )

    async def async_step_financing_delete(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Delete a financing contract after explicit selection."""
        storage = await self._async_financing_storage()
        contracts = await storage.async_load()
        if not contracts:
            return self.async_abort(reason="no_financing_contracts")
        if user_input is not None:
            financing_id = int(user_input["financing_id"])
            db_path = storage.database.db_path
            vehicle_id = storage.database.vehicle_id
            def _delete() -> None:
                import sqlite3
                with sqlite3.connect(db_path) as db:
                    db.execute(
                        "DELETE FROM vehicle_financing WHERE vehicle_id=? AND financing_id=?",
                        (vehicle_id, financing_id),
                    )
                    db.commit()
            await self.hass.async_add_executor_job(_delete)
            return await self.async_step_financing_management()
        options = [
            selector.SelectOptionDict(
                value=str(item["financing_id"]),
                label=f"{item['financing_type'].title()} · {item['start_date']} · {item.get('provider') or '-'}",
            )
            for item in contracts
        ]
        return self.async_show_form(
            step_id="financing_delete",
            data_schema=vol.Schema({
                vol.Required("financing_id"): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=options)
                )
            }),
        )

    @staticmethod
    def _cost_form_validation_error(kind: str, error: Exception) -> tuple[str, str]:
        """Map storage validation failures to a field and translated error key."""
        message = str(error).lower()
        if kind in ("insurance", "tax"):
            if "valid_to before valid_from" in message:
                return "valid_to", "cost_invalid_date_range"
            if "invalid tax date" in message:
                return ("valid_from" if "valid_from" in message else "valid_to"), "cost_invalid_date"
            if "bad frequency" in message:
                return "payment_frequency", "cost_invalid_frequency"
            if "negative premium" in message or "negative annual tax" in message:
                return ("period_premium" if kind == "insurance" else "annual_tax"), "cost_negative_amount"
            if "could not convert string to float" in message or "invalid literal" in message:
                return ("period_premium" if kind == "insurance" else "annual_tax"), "cost_invalid_amount"
            if "invalid isoformat" in message or "does not match format" in message:
                return "base", "cost_invalid_date"
            return "base", f"{kind}_invalid"
        if kind == "financing":
            if "duration" in message or "month" in message:
                return "duration_months", "cost_invalid_duration"
            if "date" in message:
                return "start_date", "cost_invalid_date"
            return "base", "invalid_financing_data"
        return "base", "expense_invalid"

    async def _async_step_leasing_form(
        self, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Create or edit one leasing contract."""
        storage = await self._async_financing_storage()
        selected: dict[str, Any] | None = None
        if self._selected_financing_id is not None:
            selected = next(
                (x for x in await storage.async_load()
                 if int(x["financing_id"]) == self._selected_financing_id),
                None,
            )
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                data = dict(user_input)
                data["financing_type"] = "leasing"
                if self._selected_financing_id is not None:
                    data["financing_id"] = self._selected_financing_id
                elif self._financing_document:
                    data.update(self._financing_document)
                # Contract end is derived exclusively from start date + duration.
                # Never trust a manually edited/displayed end date.
                try:
                    data["start_date"] = normalize_user_date(data["start_date"])
                except ValueError:
                    errors["start_date"] = "cost_invalid_date"
                    raise ValueError("invalid start_date")
                data["end_date"] = _financing_add_months_iso(
                    data["start_date"], int(data["duration_months"])
                )
                # Empty optional text fields become NULL in SQLite.
                for key in ("provider", "contract_number", "notes"):
                    if not str(data.get(key) or "").strip():
                        data[key] = None
                for key in ("purchase_price", "residual_value", "interest_rate", "annual_mileage", "excess_km_rate"):
                    if data.get(key) in ("", None):
                        data[key] = None
                saved = await storage.async_save(data)
                calculate_leasing_summary(saved)
            except (ValueError, TypeError, KeyError) as err:
                field, code = self._cost_form_validation_error("financing", err)
                if not errors:
                    errors[field] = code
                _LOGGER.warning("Financing form validation failed: %s", err)
            else:
                self._selected_financing_id = None
                self._financing_prefill = {}
                self._financing_document = {}
                return await self.async_step_financing_management()

        def d(key: str, fallback: Any = "") -> Any:
            if user_input is not None and key in user_input:
                return user_input[key]
            if selected:
                return selected.get(key, fallback)
            return self._financing_prefill.get(key, fallback)

        # TextSelector defaults must be strings. Document parsers deliberately
        # return numeric types for calculations, so normalize only at the UI
        # boundary. This avoids Home Assistant's "expected str" validation.
        def text_d(key: str, fallback: str = "") -> str:
            value = d(key, fallback)
            return "" if value is None else str(value)

        start_date = d("start_date", None)
        duration = int(d("duration_months", 48) or 48)
        calculated_end = ""
        if start_date:
            try:
                calculated_end = _financing_add_months_iso(str(start_date), duration)
            except (ValueError, TypeError):
                calculated_end = ""

        schema_fields: dict[Any, Any] = {
            vol.Optional("provider", default=text_d("provider")): selector.TextSelector(),
            vol.Optional("contract_number", default=text_d("contract_number")): selector.TextSelector(),
        }
        if start_date:
            schema_fields[vol.Required("start_date", default=str(start_date))] = selector.TextSelector()
        else:
            schema_fields[vol.Required("start_date")] = selector.TextSelector()
        schema_fields.update({
            vol.Required("duration_months", default=duration): selector.NumberSelector(selector.NumberSelectorConfig(min=1, max=240, step=1, mode=selector.NumberSelectorMode.BOX)),
            # Displayed directly below duration for clarity. It is overwritten
            # from start_date + duration_months on every save.
            vol.Optional("end_date", default=calculated_end): selector.TextSelector(),
            vol.Optional("purchase_price", default=text_d("purchase_price")): selector.TextSelector(),
            vol.Required("first_payment", default=d("first_payment", 0)): selector.NumberSelector(selector.NumberSelectorConfig(min=0, step=0.01, mode=selector.NumberSelectorMode.BOX)),
            vol.Required("regular_payment", default=d("regular_payment", 0)): selector.NumberSelector(selector.NumberSelectorConfig(min=0, step=0.01, mode=selector.NumberSelectorMode.BOX)),
            vol.Required("number_of_payments", default=d("number_of_payments", 48)): selector.NumberSelector(selector.NumberSelectorConfig(min=1, max=240, step=1, mode=selector.NumberSelectorMode.BOX)),
            vol.Optional("residual_value", default=text_d("residual_value")): selector.TextSelector(),
            vol.Optional("interest_rate", default=text_d("interest_rate")): selector.TextSelector(),
            vol.Optional("annual_mileage", default=text_d("annual_mileage")): selector.TextSelector(),
            vol.Optional("excess_km_rate", default=text_d("excess_km_rate")): selector.TextSelector(),
            vol.Required("currency", default=d("currency", self._default_cost_currency())): selector.SelectSelector(selector.SelectSelectorConfig(options=["CHF", "EUR", "GBP", "USD"])),
            vol.Optional("notes", default=text_d("notes")): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
        })

        schema = vol.Schema(schema_fields)
        return self.async_show_form(step_id="financing_add_leasing" if selected is None else "financing_edit_leasing", data_schema=schema, errors=errors)

    async def async_step_financing_edit_leasing(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the edit leasing form submission."""
        return await self._async_step_leasing_form(user_input)

    async def async_step_financing_documents(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Select a financing contract whose additional documents are managed."""
        storage = await self._async_financing_storage()
        contracts = await storage.async_load()
        if not contracts:
            return self.async_abort(reason="no_financing_contracts")
        if user_input is not None:
            self._selected_financing_id = int(user_input["financing_id"])
            return await self.async_step_financing_documents_menu()
        options = [selector.SelectOptionDict(value=str(x["financing_id"]), label=f"{x['financing_type'].title()} · {x['start_date']} · {x.get('provider') or '-'}") for x in contracts]
        return self.async_show_form(step_id="financing_documents", data_schema=vol.Schema({vol.Required("financing_id"): selector.SelectSelector(selector.SelectSelectorConfig(options=options))}))

    async def async_step_financing_documents_menu(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage additional documents for the selected financing contract."""
        if self._selected_financing_id is None:
            return await self.async_step_financing_documents()
        docs = FordTriplogFinancingDocumentStorage(self.hass)
        items = await docs.async_list_for_financing(self._selected_financing_id)
        return self.async_show_menu(
            step_id="financing_documents_menu",
            menu_options=["financing_document_view", "financing_document_add", "financing_document_delete", "financing_management"],
            description_placeholders={"document_count": str(len(items))},
        )

    async def async_step_financing_document_view(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Select and open the main contract or an additional financing document."""
        if self._selected_financing_id is None:
            return await self.async_step_financing_documents()
        storage = await self._async_financing_storage()
        contracts = await storage.async_load()
        contract = next((x for x in contracts if int(x["financing_id"]) == self._selected_financing_id), None)
        docs = FordTriplogFinancingDocumentStorage(self.hass)
        # dev8/dev9 could lose the DB link to the already persisted main
        # contract when the financing record was edited. Recover that orphaned
        # file once when it can be identified unambiguously.
        if contract and not contract.get("document_filename"):
            if await docs.async_recover_main_document(self._selected_financing_id):
                contracts = await storage.async_load()
                contract = next((x for x in contracts if int(x["financing_id"]) == self._selected_financing_id), None)
        items = await docs.async_list_for_financing(self._selected_financing_id)
        options: list[selector.SelectOptionDict] = []
        if contract and contract.get("document_filename"):
            options.append(selector.SelectOptionDict(
                value="main",
                label=f"Hauptvertrag · {contract.get('document_original_name') or contract.get('document_filename')}",
            ))
        options.extend(
            selector.SelectOptionDict(
                value=str(x["document_id"]),
                label=f"{x['original_filename']} · {str(x['created_at'])[:10]}" + (f" · {x['note']}" if x.get("note") else ""),
            )
            for x in items
        )
        if not options:
            return await self.async_step_financing_documents_menu()
        if user_input is not None:
            ref = str(user_input["document_ref"])
            document_path = (
                f"/api/ford_triplog/financing/{self._selected_financing_id}/documents/{ref}"
            )
            signed_path = async_sign_path(
                self.hass,
                document_path,
                timedelta(minutes=10),
                use_content_user=True,
            )
            try:
                base_url = get_url(
                    self.hass,
                    allow_internal=True,
                    allow_external=True,
                    allow_cloud=True,
                    allow_ip=True,
                    prefer_external=True,
                ).rstrip("/")
                self._selected_financing_document_url = f"{base_url}{signed_path}"
            except NoURLAvailableError:
                self._selected_financing_document_url = signed_path
            return await self.async_step_financing_document_open()
        return self.async_show_form(
            step_id="financing_document_view",
            data_schema=vol.Schema({
                vol.Required("document_ref"): selector.SelectSelector(selector.SelectSelectorConfig(options=options))
            }),
        )

    async def async_step_financing_document_open(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Open a financing document using the same external-step pattern as receipts."""
        if not self._selected_financing_document_url:
            return await self.async_step_financing_documents_menu()
        return self.async_external_step(
            step_id="financing_document_open",
            url=self._selected_financing_document_url,
        )

    async def async_step_financing_document_add(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Attach an additional document without changing contract values."""
        errors: dict[str, str] = {}
        if self._selected_financing_id is None:
            return await self.async_step_financing_documents()
        if user_input is not None:
            try:
                with process_uploaded_file(self.hass, user_input["financing_file"]) as uploaded_path:
                    docs = FordTriplogFinancingDocumentStorage(self.hass)
                    document = await docs.async_import(uploaded_path, original_name=uploaded_path.name)
                await docs.async_attach(
                    financing_id=self._selected_financing_id,
                    filename=document["filename"],
                    original_filename=document["original_filename"],
                    media_type=document["media_type"],
                    note=str(user_input.get("note") or "").strip() or None,
                )
                return await self.async_step_financing_documents_menu()
            except (ValueError, HomeAssistantError, OSError):
                _LOGGER.exception("Unable to attach financing document")
                errors["base"] = "financing_document_import_failed"
        return self.async_show_form(step_id="financing_document_add", data_schema=vol.Schema({
            vol.Required("financing_file"): selector.FileSelector(selector.FileSelectorConfig(accept=".pdf,.jpg,.jpeg,.png,.webp,application/pdf,image/jpeg,image/png,image/webp")),
            vol.Optional("note"): selector.TextSelector(),
        }), errors=errors)

    async def async_step_financing_document_delete(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Delete one additional financing document."""
        if self._selected_financing_id is None:
            return await self.async_step_financing_documents()
        docs = FordTriplogFinancingDocumentStorage(self.hass)
        items = await docs.async_list_for_financing(self._selected_financing_id)
        if not items:
            return await self.async_step_financing_documents_menu()
        if user_input is not None:
            await docs.async_delete_attachment(int(user_input["document_id"]), self._selected_financing_id)
            return await self.async_step_financing_documents_menu()
        options = [selector.SelectOptionDict(value=str(x["document_id"]), label=f"{x['original_filename']} · {x['created_at'][:10]}") for x in items]
        return self.async_show_form(step_id="financing_document_delete", data_schema=vol.Schema({vol.Required("document_id"): selector.SelectSelector(selector.SelectSelectorConfig(options=options))}))

    async def _async_insurance_storage(self) -> FordTriplogVehicleInsuranceStorage:
        """Return insurance storage for the selected vehicle."""
        if self._vehicle_insurance_storage is None:
            self._vehicle_insurance_storage = FordTriplogVehicleInsuranceStorage(
                self.hass,
                Path(self.hass.config.path(".storage", STORAGE_DIR)),
                self._ensure_vehicle_context_id(),
            )
            await self._vehicle_insurance_storage.async_setup()
        return self._vehicle_insurance_storage

    async def async_step_insurance_management(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage vehicle insurance periods and payment schedules."""
        return self.async_show_menu(
            step_id="insurance_management",
            menu_options=["insurance_document_upload", "insurance_add", "insurance_edit", "insurance_delete", "costs_management"],
            description_placeholders={"vehicle_name": self._context_vehicle_name()},
        )

    async def async_step_insurance_document_upload(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Import an insurance policy/invoice and prefill insurance values."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                with process_uploaded_file(self.hass, user_input["insurance_file"]) as uploaded_path:
                    docs = FordTriplogVehicleDocumentStorage(self.hass)
                    document = await docs.async_import(uploaded_path, original_name=uploaded_path.name)
                text = ""
                is_pdf = str(document["media_type"]).lower() == "application/pdf"
                if is_pdf:
                    text = await self.hass.async_add_executor_job(extract_pdf_text, document["content"])
                if not text.strip() and bool(self._options.get(CONF_OCR_ENABLED, False)):
                    content = document["content"]; name = document["original_filename"]; media = document["media_type"]
                    if is_pdf:
                        content = await self.hass.async_add_executor_job(render_pdf_page_png, document["content"], 0)
                        name = f"{Path(name).stem}_page1.png"; media = "image/png"
                    if content:
                        ocr = await self._get_ocr_client().async_analyze(filename=name, media_type=media, content=content)
                        text = str(ocr.get("raw_text") or "")
                self._insurance_prefill = extract_insurance_fields(text, str(user_input.get("document_type") or "insurance_policy"))
                doc_type = str(user_input.get("document_type") or "insurance_policy")
                await docs.async_attach(self._ensure_vehicle_context_id(), document["filename"], document["original_filename"], document["media_type"], doc_type, "Versicherungsimport")
                _LOGGER.info("Insurance document parsed: document=%s fields=%s", document["original_filename"], sorted(self._insurance_prefill))
                self._selected_insurance_id = None
                return await self.async_step_insurance_form()
            except (ValueError, HomeAssistantError, OSError, FordTriplogOCRAuthenticationError, FordTriplogOCRConnectionError, FordTriplogOCRResponseError):
                _LOGGER.exception("Unable to import insurance document")
                errors["base"] = "insurance_document_import_failed"
        types = [
            selector.SelectOptionDict(value="insurance_policy", label="Police"),
            selector.SelectOptionDict(value="insurance_invoice", label="Prämienrechnung"),
            selector.SelectOptionDict(value="insurance_other", label="Sonstiger Versicherungsbeleg"),
        ]
        return self.async_show_form(step_id="insurance_document_upload", data_schema=vol.Schema({
            vol.Required("insurance_file"): selector.FileSelector(selector.FileSelectorConfig(accept=".pdf,.jpg,.jpeg,.png,.webp,application/pdf,image/jpeg,image/png,image/webp")),
            vol.Required("document_type", default="insurance_policy"): selector.SelectSelector(selector.SelectSelectorConfig(options=types)),
        }), errors=errors)

    async def async_step_insurance_add(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Add an insurance period."""
        self._selected_insurance_id = None
        return await self.async_step_insurance_form(user_input)

    async def async_step_insurance_edit(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Select an insurance period to edit."""
        store = await self._async_insurance_storage()
        items = await store.async_load()
        if not items:
            return self.async_abort(reason="no_insurance_entries")
        if user_input is not None:
            self._selected_insurance_id = int(user_input["insurance_id"])
            return await self.async_step_insurance_form()
        options = [selector.SelectOptionDict(
            value=str(x["insurance_id"]),
            label=f"{x.get('provider') or '-'} · {x['valid_from']} – {x['valid_to']} · {x['period_premium']:.2f} {x['currency']}",
        ) for x in items]
        return self.async_show_form(step_id="insurance_edit", data_schema=vol.Schema({
            vol.Required("insurance_id"): selector.SelectSelector(selector.SelectSelectorConfig(options=options))
        }))

    async def async_step_insurance_delete(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Delete an insurance period."""
        store = await self._async_insurance_storage()
        items = await store.async_load()
        if not items:
            return self.async_abort(reason="no_insurance_entries")
        if user_input is not None:
            await store.async_delete(int(user_input["insurance_id"]))
            return await self.async_step_insurance_management()
        options = [selector.SelectOptionDict(
            value=str(x["insurance_id"]),
            label=f"{x.get('provider') or '-'} · {x['valid_from']} – {x['valid_to']}",
        ) for x in items]
        return self.async_show_form(step_id="insurance_delete", data_schema=vol.Schema({
            vol.Required("insurance_id"): selector.SelectSelector(selector.SelectSelectorConfig(options=options))
        }))

    async def async_step_insurance_form(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Create or edit one insurance period."""
        store = await self._async_insurance_storage()
        existing: dict[str, Any] = {}
        if self._selected_insurance_id is not None:
            existing = next((x for x in await store.async_load() if int(x["insurance_id"]) == self._selected_insurance_id), {})
        if self._selected_insurance_id is None and self._insurance_prefill:
            existing = dict(self._insurance_prefill)
        errors: dict[str, str] = {}
        if user_input is not None:
            # Retain submitted values even if the backend rejects the save.
            existing.update(user_input)
            try:
                data = dict(user_input)
                if self._selected_insurance_id is not None:
                    data["insurance_id"] = self._selected_insurance_id
                for date_field in ("valid_from", "valid_to", "first_payment_date"):
                    raw_date = str(data.get(date_field) or "").strip()
                    if not raw_date and date_field == "first_payment_date":
                        data[date_field] = None
                        continue
                    try:
                        data[date_field] = normalize_user_date(raw_date)
                    except ValueError:
                        errors[date_field] = "cost_invalid_date"
                if errors:
                    raise ValueError("invalid_form_dates")
                await store.async_save(data)
                self._selected_insurance_id = None
                self._insurance_prefill = {}
                return await self.async_step_insurance_management()
            except (ValueError, TypeError) as err:
                field, code = self._cost_form_validation_error("insurance", err)
                if not errors:
                    errors[field] = code
                _LOGGER.warning("Insurance form validation failed: %s", err)
        payment_options = [
            selector.SelectOptionDict(value="monthly", label="Monatlich"),
            selector.SelectOptionDict(value="quarterly", label="Vierteljährlich"),
            selector.SelectOptionDict(value="semiannual", label="Halbjährlich"),
            selector.SelectOptionDict(value="annual", label="Jährlich"),
            selector.SelectOptionDict(value="single", label="Einmalig"),
            selector.SelectOptionDict(value="individual", label="Individuell"),
        ]
        def txt(key: str, default: str = "") -> str:
            value = existing.get(key)
            return default if value is None else str(value)
        schema = vol.Schema({
            vol.Optional("provider", default=txt("provider")): selector.TextSelector(),
            vol.Optional("policy_number", default=txt("policy_number")): selector.TextSelector(),
            vol.Required("valid_from", default=txt("valid_from")): selector.TextSelector(),
            vol.Required("valid_to", default=txt("valid_to")): selector.TextSelector(),
            vol.Required("period_premium", default=txt("period_premium", "0")): selector.TextSelector(),
            vol.Required("currency", default=txt("currency", self._default_cost_currency())): selector.TextSelector(),
            vol.Required("payment_frequency", default=txt("payment_frequency", "annual")): selector.SelectSelector(selector.SelectSelectorConfig(options=payment_options)),
            vol.Optional("payment_amount", default=txt("payment_amount")): selector.TextSelector(),
            vol.Optional("first_payment_date", default=txt("first_payment_date")): selector.TextSelector(),
            vol.Optional("notes", default=txt("notes")): selector.TextSelector(),
        })
        return self.async_show_form(step_id="insurance_form", data_schema=schema, errors=errors)

    async def _async_tax_storage(self) -> FordTriplogVehicleTaxStorage:
        """Return road-tax storage for the selected vehicle."""
        if self._vehicle_tax_storage is None:
            self._vehicle_tax_storage = FordTriplogVehicleTaxStorage(
                self.hass,
                Path(self.hass.config.path(".storage", STORAGE_DIR)),
                self._ensure_vehicle_context_id(),
            )
            await self._vehicle_tax_storage.async_setup()
        return self._vehicle_tax_storage

    async def async_step_tax_management(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage annual road-tax TCO bases."""
        return self.async_show_menu(
            step_id="tax_management",
            menu_options=["tax_add", "tax_edit", "tax_delete", "costs_management"],
            description_placeholders={"vehicle_name": self._context_vehicle_name()},
        )

    async def async_step_tax_add(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._selected_tax_id = None
        return await self.async_step_tax_form(user_input)

    async def async_step_tax_edit(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        store = await self._async_tax_storage()
        items = await store.async_load()
        if not items:
            return self.async_abort(reason="no_tax_entries")
        if user_input is not None:
            self._selected_tax_id = int(user_input["tax_id"])
            return await self.async_step_tax_form()
        options = [selector.SelectOptionDict(
            value=str(x["tax_id"]),
            label=f"{x['valid_from']} – {x['valid_to']} · {x['annual_tax']:.2f} {x['currency']}",
        ) for x in items]
        return self.async_show_form(step_id="tax_edit", data_schema=vol.Schema({
            vol.Required("tax_id"): selector.SelectSelector(selector.SelectSelectorConfig(options=options))
        }))

    async def async_step_tax_delete(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        store = await self._async_tax_storage()
        items = await store.async_load()
        if not items:
            return self.async_abort(reason="no_tax_entries")
        if user_input is not None:
            await store.async_delete(int(user_input["tax_id"]))
            return await self.async_step_tax_management()
        options = [selector.SelectOptionDict(
            value=str(x["tax_id"]),
            label=f"{x['valid_from']} – {x['valid_to']} · {x['annual_tax']:.2f} {x['currency']}",
        ) for x in items]
        return self.async_show_form(step_id="tax_delete", data_schema=vol.Schema({
            vol.Required("tax_id"): selector.SelectSelector(selector.SelectSelectorConfig(options=options))
        }))

    async def async_step_tax_form(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        store = await self._async_tax_storage()
        existing: dict[str, Any] = {}
        tax_id = getattr(self, "_selected_tax_id", None)
        if tax_id is not None:
            existing = next((x for x in await store.async_load() if int(x["tax_id"]) == tax_id), {})
        errors: dict[str, str] = {}
        if user_input is not None:
            # Retain submitted values even if the backend rejects the save.
            existing.update(user_input)
            try:
                data = dict(user_input)
                if tax_id is not None:
                    data["tax_id"] = tax_id
                for date_field in ("valid_from", "valid_to"):
                    raw_date = str(data.get(date_field) or "").strip()
                    if not raw_date and date_field == "first_payment_date":
                        data[date_field] = None
                        continue
                    try:
                        data[date_field] = normalize_user_date(raw_date)
                    except ValueError:
                        errors[date_field] = "cost_invalid_date"
                if errors:
                    raise ValueError("invalid_form_dates")
                await store.async_save(data)
                self._selected_tax_id = None
                return await self.async_step_tax_management()
            except (ValueError, TypeError) as err:
                field, code = self._cost_form_validation_error("tax", err)
                if not errors:
                    errors[field] = code
                _LOGGER.warning("Tax form validation failed: %s", err)
        def txt(key: str, default: str = "") -> str:
            value = existing.get(key)
            return default if value is None else str(value)
        schema = vol.Schema({
            vol.Required("valid_from", default=txt("valid_from")): selector.TextSelector(),
            vol.Required("valid_to", default=txt("valid_to")): selector.TextSelector(),
            vol.Required("annual_tax", default=txt("annual_tax", "0")): selector.TextSelector(),
            vol.Required("currency", default=txt("currency", self._default_cost_currency())): selector.TextSelector(),
            vol.Optional("authority", default=txt("authority")): selector.TextSelector(),
            vol.Optional("notes", default=txt("notes")): selector.TextSelector(),
        })
        return self.async_show_form(step_id="tax_form", data_schema=schema, errors=errors)


    async def _async_expense_storage(self) -> FordTriplogVehicleExpenseStorage:
        if self._vehicle_expense_storage is None:
            vehicle_id = self._ensure_vehicle_context_id()
            self._vehicle_expense_storage = FordTriplogVehicleExpenseStorage(self.hass, Path(self.hass.config.path(".storage", "ford_triplog")), vehicle_id)
            await self._vehicle_expense_storage.async_setup()
        return self._vehicle_expense_storage

    async def async_step_maintenance_management(self, user_input=None):
        self._expense_group="maintenance"; return await self._async_expense_menu("maintenance_management")
    async def async_step_toll_management(self, user_input=None):
        self._expense_group="toll"; return await self._async_expense_menu("toll_management")
    async def async_step_other_cost_management(self, user_input=None):
        self._expense_group="other"; return await self._async_expense_menu("other_cost_management")
    async def _async_expense_menu(self, step_id):
        return self.async_show_menu(step_id=step_id,menu_options=["expense_add","expense_receipt_scan","expense_edit","expense_delete","expense_receipt_view","expense_receipt_delete","costs_management"],description_placeholders={"vehicle_name":self._context_vehicle_name()})

    async def async_step_expense_receipt_scan(self, user_input=None):
        """Read a cost invoice into editable suggestions; never save automatically."""
        errors = {}
        if user_input is not None:
            try:
                with process_uploaded_file(self.hass, user_input["receipt_file"]) as uploaded_path:
                    docs = FordTriplogVehicleDocumentStorage(self.hass)
                    document = await docs.async_import(
                        uploaded_path, original_name=uploaded_path.name
                    )

                # Save the uploaded document only as a pending attachment.
                # The user must still review and explicitly save the expense.
                self._selected_expense_id = None
                self._expense_prefill = {}
                self._pending_expense_document = document
                self._expense_recognition_status = "no_text"
                text = ""
                is_pdf = str(document["media_type"]).lower() == "application/pdf"
                if is_pdf:
                    text = await self.hass.async_add_executor_job(
                        extract_pdf_text, document["content"]
                    )
                    if text.strip():
                        self._expense_recognition_status = "pdf_text"

                if not text.strip() and bool(self._options.get(CONF_OCR_ENABLED, False)):
                    try:
                        content = document["content"]
                        name = str(document["original_filename"])
                        media_type = str(document["media_type"])
                        if is_pdf:
                            # The external service can handle PDFs directly
                            # when the optional local PDF renderer is missing.
                            try:
                                rendered = await self.hass.async_add_executor_job(
                                    render_pdf_page_png, content, 0
                                )
                                if rendered:
                                    content = rendered
                                    name = f"{Path(name).stem}_page1.png"
                                    media_type = "image/png"
                            except (ImportError, RuntimeError):
                                _LOGGER.debug(
                                    "PDF renderer unavailable; sending original PDF to OCR"
                                )

                        ocr = await self._get_ocr_client().async_analyze(
                            filename=name,
                            media_type=media_type,
                            content=content,
                        )
                        text = str(ocr.get("raw_text") or "")
                        if text.strip():
                            self._expense_recognition_status = "ocr"
                    except (
                        FordTriplogOCRAuthenticationError,
                        FordTriplogOCRConnectionError,
                        FordTriplogOCRResponseError,
                        ImportError,
                        RuntimeError,
                        ValueError,
                        TimeoutError,
                    ):
                        # OCR is optional, and recognition must never book
                        # expenses or prevent the manual review form.
                        _LOGGER.exception(
                            "Expense receipt OCR unavailable; manual review continues"
                        )
                        self._expense_recognition_status = "ocr_failed"

                self._expense_prefill = await self.hass.async_add_executor_job(
                    extract_expense_fields, text, self._expense_group
                )
                self._expense_receipt_plate = str(
                    self._expense_prefill.pop("receipt_registration", "") or ""
                )
                self._expense_receipt_model = str(
                    self._expense_prefill.pop("receipt_vehicle_model", "") or ""
                )
                _LOGGER.info(
                    "Expense document analysed: filename=%s extraction=%s fields=%s",
                    document["original_filename"],
                    self._expense_recognition_status,
                    sorted(self._expense_prefill),
                )
                return await self.async_step_expense_form()
            except ValueError as err:
                if (
                    str(err) == "File does not exist"
                    and getattr(self, "_pending_expense_document", None)
                ):
                    return await self.async_step_expense_form()
                _LOGGER.exception("Unable to import expense receipt")
                errors["base"] = "vehicle_document_import_failed"
            except (OSError, HomeAssistantError, TypeError):
                _LOGGER.exception("Unable to import expense receipt")
                errors["base"] = "vehicle_document_import_failed"

        return self.async_show_form(
            step_id="expense_receipt_scan",
            data_schema=vol.Schema({
                vol.Required("receipt_file"): selector.FileSelector(
                    selector.FileSelectorConfig(
                        accept=".pdf,.jpg,.jpeg,.png,.webp,application/pdf,image/jpeg,image/png,image/webp"
                    )
                )
            }),
            errors=errors,
        )
    async def async_step_expense_add(self,user_input=None):
        self._expense_prefill = {}
        self._expense_recognition_status = ""
        self._expense_receipt_plate = ""
        self._expense_receipt_model = ""
        self._selected_expense_id=None
        # A pending receipt belongs only to the current expense form session.
        self._pending_expense_document = None
        return await self.async_step_expense_form(user_input)
    async def async_step_expense_edit(self,user_input=None):
        store=await self._async_expense_storage(); items=await store.async_load(self._expense_group)
        if not items:return self.async_abort(reason="no_expense_entries")
        if user_input is not None:
            self._selected_expense_id=int(user_input["expense_selection"]); self._pending_expense_document = None; self._expense_prefill = {}; self._expense_recognition_status = ""; self._expense_receipt_plate = ""; self._expense_receipt_model = ""; return await self.async_step_expense_form()
        items = sorted(items, key=expense_sort_key, reverse=True)
        opts = [
            selector.SelectOptionDict(
                value=str(x["expense_id"]),
                label=format_expense_choice(
                    x, self._expense_group, self.hass.config.language or "en"
                ),
            )
            for x in items
        ]
        return self.async_show_form(step_id="expense_edit",data_schema=vol.Schema({vol.Required("expense_selection"):selector.SelectSelector(selector.SelectSelectorConfig(options=opts))}))
    async def async_step_expense_delete(self,user_input=None):
        store=await self._async_expense_storage(); items=await store.async_load(self._expense_group)
        if not items:return self.async_abort(reason="no_expense_entries")
        if user_input is not None:
            await store.async_delete(int(user_input["expense_selection"])); return await self._async_expense_menu({"maintenance":"maintenance_management","toll":"toll_management","other":"other_cost_management"}[self._expense_group])
        items = sorted(items, key=expense_sort_key, reverse=True)
        opts = [
            selector.SelectOptionDict(
                value=str(x["expense_id"]),
                label=format_expense_choice(
                    x, self._expense_group, self.hass.config.language or "en"
                ),
            )
            for x in items
        ]
        return self.async_show_form(step_id="expense_delete",data_schema=vol.Schema({vol.Required("expense_selection"):selector.SelectSelector(selector.SelectSelectorConfig(options=opts))}))
    async def _async_expense_receipt_items(self):
        store=await self._async_expense_storage()
        expenses=await store.async_load(self._expense_group)
        expense_ids={int(x["expense_id"]):x for x in expenses}
        docs=FordTriplogVehicleDocumentStorage(self.hass)
        vid=self._ensure_vehicle_context_id()
        items=await docs.async_list(vid)
        result=[]
        for doc in items:
            dtype=str(doc.get("document_type") or "")
            if not dtype.startswith("expense_"):
                continue
            try: eid=int(dtype.split("_",1)[1])
            except (ValueError,IndexError): continue
            expense=expense_ids.get(eid)
            if expense is not None: result.append((doc,expense))
        return result

    async def async_step_expense_receipt_view(self,user_input=None):
        pairs=await self._async_expense_receipt_items()
        if not pairs: return await self._async_expense_menu({"maintenance":"maintenance_management","toll":"toll_management","other":"other_cost_management"}[self._expense_group])
        if user_input is not None:
            vid=self._ensure_vehicle_context_id(); ref=str(user_input["document_id"])
            path=f"/api/ford_triplog/vehicle/{vid}/documents/{ref}"; signed=async_sign_path(self.hass,path,timedelta(minutes=10),use_content_user=True)
            try:self._selected_vehicle_document_url=f"{get_url(self.hass,allow_internal=True,allow_external=True,allow_cloud=True,allow_ip=True,prefer_external=True).rstrip('/')}{signed}"
            except NoURLAvailableError:self._selected_vehicle_document_url=signed
            return await self.async_step_vehicle_document_open()
        opts=[selector.SelectOptionDict(value=str(doc["document_id"]),label=f"{exp.get('expense_date') or exp.get('expense_year') or exp.get('valid_from') or '—'} · {exp.get('category')} · {doc.get('original_filename')}") for doc,exp in pairs]
        return self.async_show_form(step_id="expense_receipt_view",data_schema=vol.Schema({vol.Required("document_id"):selector.SelectSelector(selector.SelectSelectorConfig(options=opts))}))

    async def async_step_expense_receipt_delete(self,user_input=None):
        pairs=await self._async_expense_receipt_items(); docs=FordTriplogVehicleDocumentStorage(self.hass); vid=self._ensure_vehicle_context_id()
        if not pairs: return await self._async_expense_menu({"maintenance":"maintenance_management","toll":"toll_management","other":"other_cost_management"}[self._expense_group])
        if user_input is not None:
            await docs.async_delete(vid,int(user_input["document_id"]))
            return await self._async_expense_menu({"maintenance":"maintenance_management","toll":"toll_management","other":"other_cost_management"}[self._expense_group])
        opts=[selector.SelectOptionDict(value=str(doc["document_id"]),label=f"{exp.get('expense_date') or exp.get('expense_year') or exp.get('valid_from') or '—'} · {exp.get('category')} · {doc.get('original_filename')}") for doc,exp in pairs]
        return self.async_show_form(step_id="expense_receipt_delete",data_schema=vol.Schema({vol.Required("document_id"):selector.SelectSelector(selector.SelectSelectorConfig(options=opts))}))

    async def async_step_expense_form(self, user_input=None):
        """Create or edit a variable vehicle expense without losing entered values."""
        store = await self._async_expense_storage()
        existing = {}
        eid = self._selected_expense_id
        if eid is not None:
            existing = next((x for x in await store.async_load(self._expense_group) if int(x["expense_id"]) == eid), {})

        errors = {}
        receipt_plate = self._expense_receipt_plate if eid is None else ""
        selected_plate = ""
        if receipt_plate:
            try:
                selected_details = await FordTriplogVehicleDocumentStorage(
                    self.hass
                ).async_get_details(self._ensure_vehicle_context_id()) or {}
                selected_plate = str(selected_details.get("registration_number") or "")
            except (OSError, ValueError, TypeError):
                _LOGGER.exception("Unable to read selected vehicle registration")
        vehicle_check = compare_receipt_registration(receipt_plate, selected_plate)
        form_values = dict(existing)
        if eid is None and self._expense_prefill:
            form_values.update(self._expense_prefill)
        if user_input is not None:
            # Keep the submitted values when validation fails. File upload objects are
            # intentionally not reused as defaults because HA FileSelector cannot do so.
            form_values.update({k: v for k, v in user_input.items() if k != "receipt_file"})
            try:
                if vehicle_check == "mismatch" and not user_input.get(
                    "confirm_receipt_vehicle", False
                ):
                    raise ValueError("expense_vehicle_mismatch_unconfirmed")
                # Persist a newly selected receipt *before* validating the other
                # fields. Home Assistant's upload token is temporary and cannot
                # safely be submitted a second time after a validation error.
                # The persistent copy stays pending until the expense itself is
                # successfully saved, then it is attached to that expense.
                upload_id = user_input.get("receipt_file")
                if upload_id and not getattr(self, "_pending_expense_document", None):
                    with process_uploaded_file(self.hass, upload_id) as uploaded_path:
                        docs = FordTriplogVehicleDocumentStorage(self.hass)
                        self._pending_expense_document = await docs.async_import(
                            uploaded_path, original_name=uploaded_path.name
                        )

                data = dict(user_input)
                data.pop("receipt_file", None)
                data.pop("confirm_receipt_vehicle", None)
                data["expense_group"] = self._expense_group
                if eid is not None:
                    data["expense_id"] = eid
                saved = await store.async_save(data)
                pending_doc = getattr(self, "_pending_expense_document", None)
                if pending_doc:
                    docs = FordTriplogVehicleDocumentStorage(self.hass)
                    await docs.async_attach(
                        self._ensure_vehicle_context_id(), pending_doc["filename"], pending_doc["original_filename"],
                        pending_doc["media_type"], f"expense_{saved['expense_id']}",
                        str(user_input.get("notes") or "").strip() or None,
                    )
                    self._pending_expense_document = None
                self._selected_expense_id = None
                self._expense_prefill = {}
                self._expense_recognition_status = ""
                self._expense_receipt_plate = ""
                self._expense_receipt_model = ""
                return await self._async_expense_menu({"maintenance":"maintenance_management","toll":"toll_management","other":"other_cost_management"}[self._expense_group])
            except ValueError as err:
                # Storage returns stable field-oriented validation codes in the exception.
                code = str(err)
                field_map = {
                    "category_required": "category", "invalid_category": "category",
                    "amount_required": "amount", "invalid_amount": "amount", "negative_amount": "amount",
                    "invalid_expense_date": "expense_date", "invalid_year": "expense_year",
                    "missing_date_or_year": "expense_date", "missing_toll_date_or_year": "expense_year",
                    "invalid_valid_from": "valid_from", "invalid_valid_to": "valid_to",
                    "both_validity_dates_required": "valid_to", "invalid_validity_range": "valid_to",
                    "invalid_odometer": "odometer_km",
                }
                if code == "expense_vehicle_mismatch_unconfirmed":
                    errors["base"] = code
                else:
                    errors[field_map.get(code, "base")] = f"expense_{code}" if code in field_map else "expense_invalid"
            except (TypeError, HomeAssistantError, OSError):
                errors["base"] = "expense_invalid"

        def v(k, d=""):
            value = form_values.get(k)
            return d if value is None else str(value)

        lang = (self.hass.config.language or "en").lower().split("-")[0]
        labels = {
          "de": {
            "maintenance":[("service","Service"),("repair","Reparatur"),("tires","Reifen / Räder"),("wear","Verschleissteile"),("care","Fahrzeugpflege"),("accessories","Zubehör"),("other","Sonstiges")],
            "toll":[("vignette","Vignette"),("road_toll","Strassenmaut"),("tunnel_pass","Tunnel / Pass"),("bridge","Brücke"),("ferry","Fähre"),("other","Sonstiges")],
            "other":[("registration_document","Fahrzeugausweis / Zulassung"),("plates","Kontrollschilder"),("mutation","Mutation"),("admin_fee","Administrative Gebühr"),("roadside_assistance","Pannenhilfe"),("other","Sonstiges")]},
          "en": {
            "maintenance":[("service","Service"),("repair","Repair"),("tires","Tyres / wheels"),("wear","Wear parts"),("care","Vehicle care"),("accessories","Accessories"),("other","Other")],
            "toll":[("vignette","Vignette"),("road_toll","Road toll"),("tunnel_pass","Tunnel / mountain pass"),("bridge","Bridge"),("ferry","Ferry"),("other","Other")],
            "other":[("registration_document","Registration document"),("plates","Licence plates"),("mutation","Registration change"),("admin_fee","Administrative fee"),("roadside_assistance","Roadside assistance"),("other","Other")]},
          "pl": {
            "maintenance":[("service","Serwis"),("repair","Naprawa"),("tires","Opony / koła"),("wear","Części eksploatacyjne"),("care","Pielęgnacja pojazdu"),("accessories","Akcesoria"),("other","Inne")],
            "toll":[("vignette","Winieta"),("road_toll","Opłata drogowa"),("tunnel_pass","Tunel / przełęcz"),("bridge","Most"),("ferry","Prom"),("other","Inne")],
            "other":[("registration_document","Dowód rejestracyjny / rejestracja"),("plates","Tablice rejestracyjne"),("mutation","Zmiana rejestracyjna"),("admin_fee","Opłata administracyjna"),("roadside_assistance","Pomoc drogowa"),("other","Inne")]}}
        opts = [selector.SelectOptionDict(value=a, label=b) for a,b in labels.get(lang, labels["en"])[self._expense_group]]
        category_default = v("category")
        if category_default not in {x[0] for x in labels["en"][self._expense_group]}:
            category_default = opts[0]["value"]
        # HA shows the receipt check in the visible form description.
        # Only a genuine mismatch needs an extra confirmation field.
        schema = {}
        if vehicle_check == "mismatch":
            schema[vol.Optional(
                "confirm_receipt_vehicle",
                default=bool(form_values.get("confirm_receipt_vehicle", False)),
            )] = selector.BooleanSelector()

        schema.update({
            vol.Required("category", default=category_default): selector.SelectSelector(selector.SelectSelectorConfig(options=opts)),
            vol.Optional("description", default=v("description")): selector.TextSelector(),
            vol.Required("amount", default=v("amount", "" if getattr(self, "_pending_expense_document", None) else "0")): selector.TextSelector(),
            vol.Required("currency", default=v("currency", self._default_cost_currency())): selector.TextSelector(),
        })
        date_value = v("expense_date").strip()
        if date_value:
            schema[vol.Optional("expense_date", default=date_value)] = selector.DateSelector()
        else:
            schema[vol.Optional("expense_date")] = selector.DateSelector()
        if not date_value:
            schema[vol.Optional("expense_year", default=v("expense_year"))] = selector.TextSelector()
        schema[vol.Optional("provider", default=v("provider"))] = selector.TextSelector()
        if (not self._expense_recognition_status) or v("country"):
            schema[vol.Optional("country", default=v("country"))] = selector.TextSelector()
        schema[vol.Optional("odometer_km", default=v("odometer_km"))] = selector.TextSelector()
        if self._expense_group == "toll" or v("valid_from") or v("valid_to"):
            for field in ("valid_from", "valid_to"):
                date_default = v(field).strip()
                key = (
                    vol.Optional(field, default=date_default)
                    if date_default else vol.Optional(field)
                )
                schema[key] = selector.DateSelector()
        if (not self._expense_recognition_status) or v("notes"):
            schema[vol.Optional("notes", default=v("notes"))] = selector.TextSelector()
        if not getattr(self, "_pending_expense_document", None):
            schema[vol.Optional("receipt_file")] = selector.FileSelector(
                selector.FileSelectorConfig(
                    accept=".pdf,.jpg,.jpeg,.png,.webp,application/pdf,image/jpeg,image/png,image/webp"
                )
            )
        is_german = lang == "de"
        if vehicle_check == "match":
            check_text = (
                f"Beleg-Kontrollschild {receipt_plate} stimmt mit dem ausgewählten Fahrzeug überein."
                if is_german else
                f"Receipt plate {receipt_plate} matches the selected vehicle."
            )
        elif vehicle_check == "mismatch":
            check_text = (
                f"ACHTUNG: Beleg-Kontrollschild {receipt_plate} stimmt nicht mit "
                f"dem Fahrzeug-Kontrollschild {selected_plate} überein. "
                f"Zuordnung nur nach ausdrücklicher Bestätigung!"
                if is_german else
                f"WARNING: Receipt plate {receipt_plate} differs from the "
                f"selected vehicle plate {selected_plate}. Explicit confirmation is required."
            )
        elif vehicle_check == "unverified":
            check_text = (
                f"Beleg-Kontrollschild {receipt_plate}: Beim ausgewählten Fahrzeug "
                f"ist kein Kontrollschild hinterlegt. Bitte Zuordnung prüfen."
                if is_german else
                f"Receipt plate {receipt_plate}: No registration is stored "
                f"for the selected vehicle. Please verify the assignment."
            )
        else:
            check_text = (
                "Kein Kontrollschild auf dem Beleg erkannt. Bitte Fahrzeugzuordnung prüfen."
                if is_german else
                "No registration plate found on receipt. Please verify the selected vehicle."
            ) if self._expense_recognition_status else ""
        if receipt_plate and self._expense_receipt_model:
            check_text += (
                f" | Beleg-Fahrzeug: {self._expense_receipt_model}"
                if is_german else
                f" | Receipt vehicle: {self._expense_receipt_model}"
            )
        return self.async_show_form(
            step_id="expense_form",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={"vehicle_check": check_text},
        )

    async def async_step_vehicle_data_management(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage vehicle master data and vehicle documents."""
        return self.async_show_menu(step_id="vehicle_data_management", menu_options=["vehicle_registration_upload", "vehicle_registration_manual", "vehicle_warranty_management", "vehicle_document_view", "vehicle_document_add", "vehicle_document_delete", "init"], description_placeholders={"vehicle_name": self._context_vehicle_name()})

    async def async_step_vehicle_warranty_management(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage warranty periods and warranty documents."""
        return self.async_show_menu(
            step_id="vehicle_warranty_management",
            menu_options=["vehicle_warranty_edit", "vehicle_warranty_document_view", "vehicle_warranty_document_add", "vehicle_data_management"],
            description_placeholders={"vehicle_name": self._context_vehicle_name()},
        )

    async def async_step_vehicle_warranty_edit(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Edit vehicle, EV component and HV battery warranty limits."""
        vid = self._ensure_vehicle_context_id()
        docs = FordTriplogVehicleDocumentStorage(self.hass)
        details = await docs.async_get_details(vid) or {}
        first_registration = str(details.get("first_registration") or "").strip()
        store = FordTriplogVehicleWarrantyStorage(self.hass)
        current = await store.async_get(vid)
        if user_input is not None:
            await store.async_save_all(vid, dict(user_input))
            return await self.async_step_vehicle_warranty_management()
        def val(kind: str, field: str) -> str:
            v = (current.get(kind) or {}).get(field)
            return "" if v is None else str(v)
        ends = []
        labels = (("vehicle", "Fahrzeug"), ("ev_components", "EV-Komponenten"), ("hv_battery", "HV-Batterie"))
        for kind, label in labels:
            end = warranty_end_date(first_registration, (current.get(kind) or {}).get("duration_years"))
            if end:
                ends.append(f"{label}: {end}")
        end_text = " · ".join(ends) if ends else "wird aus Erstzulassung + Jahren berechnet"
        schema = vol.Schema({
            vol.Optional("vehicle_years", default=val("vehicle", "duration_years")): selector.TextSelector(),
            vol.Optional("vehicle_km", default=val("vehicle", "mileage_limit_km")): selector.TextSelector(),
            vol.Optional("ev_components_years", default=val("ev_components", "duration_years")): selector.TextSelector(),
            vol.Optional("ev_components_km", default=val("ev_components", "mileage_limit_km")): selector.TextSelector(),
            vol.Optional("hv_battery_years", default=val("hv_battery", "duration_years")): selector.TextSelector(),
            vol.Optional("hv_battery_km", default=val("hv_battery", "mileage_limit_km")): selector.TextSelector(),
        })
        return self.async_show_form(step_id="vehicle_warranty_edit", data_schema=schema, description_placeholders={"first_registration": first_registration or "nicht hinterlegt", "end_dates": end_text})

    async def async_step_vehicle_warranty_document_add(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Add a warranty document to the shared vehicle document store."""
        errors = {}; vid = self._ensure_vehicle_context_id()
        if user_input is not None:
            try:
                with process_uploaded_file(self.hass, user_input["vehicle_file"]) as uploaded_path:
                    docs = FordTriplogVehicleDocumentStorage(self.hass); doc = await docs.async_import(uploaded_path, original_name=uploaded_path.name)
                await docs.async_attach(vid, doc["filename"], doc["original_filename"], doc["media_type"], str(user_input["document_type"]), str(user_input.get("note") or "").strip() or None)
                return await self.async_step_vehicle_warranty_management()
            except (ValueError, HomeAssistantError, OSError):
                _LOGGER.exception("Unable to attach warranty document"); errors["base"] = "vehicle_document_import_failed"
        types = [selector.SelectOptionDict(value="warranty_proof", label="Garantienachweis"), selector.SelectOptionDict(value="warranty_terms", label="Garantiebedingungen")]
        return self.async_show_form(step_id="vehicle_warranty_document_add", data_schema=vol.Schema({vol.Required("vehicle_file"): selector.FileSelector(selector.FileSelectorConfig(accept=".pdf,.jpg,.jpeg,.png,.webp,application/pdf,image/jpeg,image/png,image/webp")), vol.Required("document_type", default="warranty_proof"): selector.SelectSelector(selector.SelectSelectorConfig(options=types)), vol.Optional("note"): selector.TextSelector()}), errors=errors)

    async def async_step_vehicle_warranty_document_view(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """View warranty documents already stored for the vehicle."""
        docs = FordTriplogVehicleDocumentStorage(self.hass); vid = self._ensure_vehicle_context_id()
        items = [x for x in await docs.async_list(vid) if x.get("document_type") in ("warranty_proof", "warranty_terms")]
        if not items:
            return await self.async_step_vehicle_warranty_management()
        if user_input is not None:
            path = f"/api/ford_triplog/vehicle/{vid}/documents/{user_input['document_ref']}"; signed = async_sign_path(self.hass, path, timedelta(minutes=10), use_content_user=True)
            try: url = f"{get_url(self.hass,allow_internal=True,allow_external=True,allow_cloud=True,allow_ip=True,prefer_external=True).rstrip('/')}{signed}"
            except NoURLAvailableError: url = signed
            self._selected_vehicle_document_url = url
            return await self.async_step_vehicle_document_open()
        opts = [selector.SelectOptionDict(value=str(x["document_id"]), label=f"{('Garantienachweis' if x['document_type']=='warranty_proof' else 'Garantiebedingungen')} · {x['original_filename']}") for x in items]
        return self.async_show_form(step_id="vehicle_warranty_document_view", data_schema=vol.Schema({vol.Required("document_ref"): selector.SelectSelector(selector.SelectSelectorConfig(options=opts))}))

    async def async_step_vehicle_registration_upload(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Upload vehicle registration and prefill master data."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                with process_uploaded_file(self.hass, user_input["vehicle_file"]) as uploaded_path:
                    docs=FordTriplogVehicleDocumentStorage(self.hass)
                    document=await docs.async_import(uploaded_path, original_name=uploaded_path.name)
                self._vehicle_registration_document={"registration_document_filename":document["filename"],"registration_document_original_name":document["original_filename"]}
                text=""; is_pdf=str(document["media_type"]).lower()=="application/pdf"
                if is_pdf:
                    text=await self.hass.async_add_executor_job(extract_pdf_text,document["content"])
                if not text.strip() and bool(self._options.get(CONF_OCR_ENABLED,False)):
                    content=document["content"]; name=document["original_filename"]; media=document["media_type"]
                    if is_pdf:
                        content=await self.hass.async_add_executor_job(render_vehicle_registration_png,document["content"],0); name=f"{Path(name).stem}_page1.png"; media="image/png"
                    if content:
                        ocr=await self._get_ocr_client().async_analyze(filename=name,media_type=media,content=content); text=str(ocr.get("raw_text") or "")
                    _LOGGER.info("Vehicle registration OCR completed: document=%s chars=%s", document["original_filename"], len(text.strip()))
                runtime_data = self._get_context_runtime_data()
                vehicle_data = runtime_data.get("vehicle") or {}
                vehicle_config = self._get_context_config()
                expected_vin = str(vehicle_data.get("vin") or vehicle_config.get("vin") or vehicle_config.get("vehicle_vin") or "").strip() or None
                self._vehicle_registration_prefill=extract_vehicle_registration_fields(text, expected_vin=expected_vin)
                _LOGGER.info("Vehicle registration fields recognized: document=%s fields=%s", document["original_filename"], sorted(self._vehicle_registration_prefill))
                existing_details = await docs.async_get_details(self._ensure_vehicle_context_id()) or {}
                tracked_fields = ("vin", "registration_number", "make", "model", "first_registration", "type_approval", "power_kw", "empty_weight_kg", "gross_weight_kg")
                field_sources = {
                    field: ("document" if field in self._vehicle_registration_prefill else "existing_db" if existing_details.get(field) not in (None, "") else "empty")
                    for field in tracked_fields
                }
                _LOGGER.info("Vehicle registration field sources: document=%s sources=%s", document["original_filename"], field_sources)
                return await self.async_step_vehicle_registration_manual()
            except ValueError as err:
                # Home Assistant removes the temporary upload file after the
                # upload context has been consumed. The frontend can submit the
                # same upload id again while moving to the review form. If the
                # registration document was already persisted, continue with
                # that copy instead of failing the flow. This mirrors the
                # proven financing-document upload behaviour.
                if str(err) == "File does not exist" and self._vehicle_registration_document:
                    _LOGGER.debug(
                        "Vehicle registration upload temp file already consumed; using stored document %s",
                        self._vehicle_registration_document.get("registration_document_filename"),
                    )
                    return await self.async_step_vehicle_registration_manual()
                _LOGGER.exception("Unable to import vehicle registration document")
                errors["base"] = "vehicle_document_import_failed"
            except (HomeAssistantError, OSError):
                _LOGGER.exception("Unable to import vehicle registration document")
                errors["base"] = "vehicle_document_import_failed"
            except (
                FordTriplogOCRAuthenticationError,
                FordTriplogOCRConnectionError,
                FordTriplogOCRResponseError,
                ImportError,
                RuntimeError,
            ):
                # The document has already been imported persistently. OCR is
                # only a convenience, so recognition errors must not discard
                # the vehicle document or block manual data entry.
                _LOGGER.exception(
                    "Vehicle registration recognition failed; continuing with manual review"
                )
                return await self.async_step_vehicle_registration_manual()
        return self.async_show_form(step_id="vehicle_registration_upload",data_schema=vol.Schema({vol.Required("vehicle_file"):selector.FileSelector(selector.FileSelectorConfig(accept=".pdf,.jpg,.jpeg,.png,.webp,application/pdf,image/jpeg,image/png,image/webp"))}),errors=errors)

    async def async_step_vehicle_registration_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Review/edit vehicle master data."""
        docs=FordTriplogVehicleDocumentStorage(self.hass); vehicle_id=self._ensure_vehicle_context_id(); existing=await docs.async_get_details(vehicle_id) or {}
        pre={**existing,**self._vehicle_registration_prefill}
        errors: dict[str, str] = {}
        if user_input is not None:
            pre.update(user_input)
            data = dict(user_input)
            raw_registration = str(data.get("first_registration") or "").strip()
            if raw_registration:
                try:
                    data["first_registration"] = normalize_user_date(raw_registration)
                except ValueError:
                    errors["first_registration"] = "cost_invalid_date"
            if not errors:
                data.update(self._vehicle_registration_document or {k:existing.get(k) for k in ("registration_document_filename","registration_document_original_name")})
                await docs.async_save_details(vehicle_id,data); self._vehicle_registration_prefill={}; self._vehicle_registration_document={}
                return await self.async_step_vehicle_data_management()
        def d(k): return "" if pre.get(k) is None else str(pre.get(k))
        schema=vol.Schema({vol.Optional("vin",default=d("vin")):selector.TextSelector(),vol.Optional("registration_number",default=d("registration_number")):selector.TextSelector(),vol.Optional("make",default=d("make")):selector.TextSelector(),vol.Optional("model",default=d("model")):selector.TextSelector(),vol.Optional("first_registration",default=d("first_registration")):selector.TextSelector(),vol.Optional("type_approval",default=d("type_approval")):selector.TextSelector(),vol.Optional("power_kw",default=d("power_kw")):selector.TextSelector(),vol.Optional("empty_weight_kg",default=d("empty_weight_kg")):selector.TextSelector(),vol.Optional("gross_weight_kg",default=d("gross_weight_kg")):selector.TextSelector()})
        return self.async_show_form(step_id="vehicle_registration_manual",data_schema=schema,errors=errors)

    async def async_step_vehicle_document_add(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors={}; vehicle_id=self._ensure_vehicle_context_id()
        if user_input is not None:
            try:
                with process_uploaded_file(self.hass,user_input["vehicle_file"]) as uploaded_path:
                    docs=FordTriplogVehicleDocumentStorage(self.hass); doc=await docs.async_import(uploaded_path,original_name=uploaded_path.name)
                await docs.async_attach(vehicle_id,doc["filename"],doc["original_filename"],doc["media_type"],str(user_input["document_type"]),str(user_input.get("note") or "").strip() or None)
                return await self.async_step_vehicle_data_management()
            except (ValueError,HomeAssistantError,OSError): errors["base"]="vehicle_document_import_failed"
        types=[selector.SelectOptionDict(value="ivi",label="IVI"),selector.SelectOptionDict(value="coc",label="CoC"),selector.SelectOptionDict(value="warranty_proof",label="Garantienachweis"),selector.SelectOptionDict(value="warranty_terms",label="Garantiebedingungen"),selector.SelectOptionDict(value="service",label="Service-/Wartungsdokument"),selector.SelectOptionDict(value="other",label="Sonstiges")]
        return self.async_show_form(step_id="vehicle_document_add",data_schema=vol.Schema({vol.Required("vehicle_file"):selector.FileSelector(selector.FileSelectorConfig(accept=".pdf,.jpg,.jpeg,.png,.webp,application/pdf,image/jpeg,image/png,image/webp")),vol.Required("document_type",default="other"):selector.SelectSelector(selector.SelectSelectorConfig(options=types)),vol.Optional("note"):selector.TextSelector()}),errors=errors)

    async def async_step_vehicle_document_view(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        docs=FordTriplogVehicleDocumentStorage(self.hass); vid=self._ensure_vehicle_context_id(); details=await docs.async_get_details(vid) or {}; items=await docs.async_list(vid); options=[]
        if details.get("registration_document_filename"): options.append(selector.SelectOptionDict(value="registration",label=f"Fahrzeugausweis / Fahrzeugschein · {details.get('registration_document_original_name') or details.get('registration_document_filename')}"))
        options.extend(selector.SelectOptionDict(value=str(x["document_id"]),label=f"{x['document_type']} · {x['original_filename']}"+(f" · {x['note']}" if x.get('note') else "")) for x in items)
        if not options:return await self.async_step_vehicle_data_management()
        if user_input is not None:
            path=f"/api/ford_triplog/vehicle/{vid}/documents/{user_input['document_ref']}"; signed=async_sign_path(self.hass,path,timedelta(minutes=10),use_content_user=True)
            try:self._selected_vehicle_document_url=f"{get_url(self.hass,allow_internal=True,allow_external=True,allow_cloud=True,allow_ip=True,prefer_external=True).rstrip('/')}{signed}"
            except NoURLAvailableError:self._selected_vehicle_document_url=signed
            return await self.async_step_vehicle_document_open()
        return self.async_show_form(step_id="vehicle_document_view",data_schema=vol.Schema({vol.Required("document_ref"):selector.SelectSelector(selector.SelectSelectorConfig(options=options))}))

    async def async_step_vehicle_document_open(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Open a vehicle document using a registered external flow step."""
        if not self._selected_vehicle_document_url:
            return await self.async_step_vehicle_data_management()
        return self.async_external_step(
            step_id="vehicle_document_open",
            url=self._selected_vehicle_document_url,
        )

    async def async_step_vehicle_document_delete(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        docs=FordTriplogVehicleDocumentStorage(self.hass); vid=self._ensure_vehicle_context_id(); items=await docs.async_list(vid)
        if not items:return await self.async_step_vehicle_data_management()
        if user_input is not None:
            await docs.async_delete(vid,int(user_input["document_id"])); return await self.async_step_vehicle_data_management()
        opts=[selector.SelectOptionDict(value=str(x["document_id"]),label=f"{x['original_filename']} · {x['document_type']}") for x in items]
        return self.async_show_form(step_id="vehicle_document_delete",data_schema=vol.Schema({vol.Required("document_id"):selector.SelectSelector(selector.SelectSelectorConfig(options=opts))}))

    def _currency_store(self) -> Store:
        """Return the shared settings store for all Triplog vehicles."""
        domain_data = self.hass.data.setdefault(DOMAIN, {})
        store = domain_data.get("currency_store")
        if store is None:
            store = domain_data["currency_store"] = Store(
                self.hass, 1, f"{DOMAIN}.currency"
            )
        return store

    async def _async_default_currency(self) -> str:
        settings = await self._currency_store().async_load() or {}
        currency = settings.get(CONF_DEFAULT_CURRENCY) or self.hass.config.currency
        return currency if is_currency_code(currency) else "CHF"

    @staticmethod
    def _currency_selector(current: str) -> selector.SelectSelector:
        return selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=sorted(set(EUROPEAN_CURRENCIES) | {current})
            )
        )

    async def async_step_general_settings(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Manage general integration settings."""

        context_entry = self._get_context_config_entry()
        context_config = self._get_context_config()

        default_currency = await self._async_default_currency()
        if user_input is not None:
            user_input = dict(user_input)
            currency = user_input.pop(CONF_DEFAULT_CURRENCY, default_currency)
            if is_currency_code(currency):
                await self._currency_store().async_save({CONF_DEFAULT_CURRENCY: currency})
            updated_options = dict(context_entry.options)
            updated_options.update(user_input)

            self.hass.config_entries.async_update_entry(
                context_entry,
                options=updated_options,
            )
            return await self.async_step_settings()

        return self.async_show_form(
            step_id="general_settings",
            data_schema=self.add_suggested_values_to_schema(
                self._build_options_schema().extend(
                    {vol.Required(CONF_DEFAULT_CURRENCY, default=default_currency):
                     self._currency_selector(default_currency)}
                ),
                context_config,
            ),
        )


    async def _async_get_charging_site_translations(self) -> dict[str, str]:
        """Load charging-site translations once for this options flow."""

        if self._charging_site_translations is not None:
            return self._charging_site_translations

        translations = await async_get_translations(
            self.hass,
            self.hass.config.language,
            "common",
            {DOMAIN},
        )

        defaults = {
            "home": "Home",
            "work": "Work",
            "public": "Public",
            "private": "Private",
            "dealer": "Dealer",
            "hotel": "Hotel",
            "other": "Other",
            "custom": "Custom",
            "location": "Charging location",
            "unknown_location": "Unknown charging location",
            "new_location": "+ New charging location",
            "pending_locations": "⚠ Newly detected charging locations ({count})",
            "save": "Save",
            "delete": "Delete",
            "back": "Back to charging locations",
            "step": "Step",
            "no_progress": "No progress messages yet.",
            "stored_one": "1 custom charging location saved.",
            "stored_many": "{count} custom charging locations saved.",
            "pending_one": (
                "1 unknown charging location was detected. "
                "It can now be saved as a custom charging location."
            ),
            "pending_many": (
                "{count} unknown charging locations were detected. "
                "They can now be saved as custom charging locations."
            ),
        }

        self._charging_site_translations = {
            key: translations.get(
                f"component.{DOMAIN}.common.charging_site_{key}",
                default,
            )
            for key, default in defaults.items()
        }
        return self._charging_site_translations

    async def _async_ensure_charging_site_storages(self) -> None:
        """Initialize user and pending charging-site storages lazily."""

        if self._user_charging_site_storage is None:
            self._user_charging_site_storage = UserChargingSiteStorage(
                self.hass
            )
        if self._pending_charging_site_storage is None:
            self._pending_charging_site_storage = PendingChargingSiteStorage(
                self.hass
            )

        await self._user_charging_site_storage.async_setup()
        await self._pending_charging_site_storage.async_setup()

    async def async_step_user_places(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show user-defined place navigation."""

        return self.async_show_menu(
            step_id="user_places",
            menu_options=[
                "user_place_new",
                "user_place_selection",
                "init",
            ],
        )

    async def async_step_user_place_new(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Create a new user-defined place."""

        self._selected_user_place = None
        return await self.async_step_user_place_edit(user_input)

    async def async_step_user_place_selection(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select a user-defined place."""

        errors: dict[str, str] = {}
        try:
            places = await self._get_user_place_storage().async_load()
        except (HomeAssistantError, OSError, ValueError):
            places = []
            errors["base"] = "user_place_load_failed"

        if user_input is not None:
            selection = str(user_input.get(CONF_USER_PLACE_SELECTION) or "")
            if selection == USER_PLACE_BACK:
                return await self.async_step_user_places()
            selected = next(
                (place for place in places if place.get("place_id") == selection),
                None,
            )
            if selected is None:
                errors["base"] = "user_place_not_found"
            else:
                self._selected_user_place = selected
                return await self.async_step_user_place_edit()

        options = [
            selector.SelectOptionDict(
                value=USER_PLACE_BACK,
                label=await self._selection_back_label(),
            )
        ]
        options.extend(
            selector.SelectOptionDict(
                value=str(place.get("place_id") or ""),
                label=(
                    f"{place.get('name', '—')} · "
                    f"{place.get('category') or '—'} · "
                    f"{place.get('radius_m', DEFAULT_USER_PLACE_RADIUS_M)} m"
                ),
            )
            for place in sorted(
                places,
                key=lambda item: str(item.get("name") or "").casefold(),
            )
        )

        return self.async_show_form(
            step_id="user_place_selection",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_USER_PLACE_SELECTION,
                        default=options[0]["value"],
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={"place_count": str(len(places))},
        )

    async def async_step_user_place_edit(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Create or edit one user-defined place."""

        errors: dict[str, str] = {}
        existing = dict(self._selected_user_place or {})

        if user_input is not None:
            action = str(user_input.get(CONF_USER_PLACE_ACTION) or USER_PLACE_ACTION_SAVE)
            if action == USER_PLACE_ACTION_BACK:
                return await (
                    self.async_step_user_place_selection()
                    if existing
                    else self.async_step_user_places()
                )
            if action == USER_PLACE_ACTION_DELETE and existing:
                try:
                    await self._get_user_place_storage().async_delete(
                        str(existing.get("place_id") or "")
                    )
                except (HomeAssistantError, OSError, ValueError):
                    errors["base"] = "user_place_delete_failed"
                else:
                    self._selected_user_place = None
                    return await self.async_step_user_place_selection()
            elif action == USER_PLACE_ACTION_SAVE:
                changes = {
                    "name": user_input.get(CONF_USER_PLACE_NAME),
                    "category": user_input.get(CONF_USER_PLACE_CATEGORY, ""),
                    "description": user_input.get(CONF_USER_PLACE_DESCRIPTION, ""),
                    "latitude": user_input.get(CONF_USER_PLACE_LATITUDE),
                    "longitude": user_input.get(CONF_USER_PLACE_LONGITUDE),
                    "radius_m": user_input.get(CONF_USER_PLACE_RADIUS),
                    "icon": user_input.get(CONF_USER_PLACE_ICON, ""),
                }
                try:
                    storage = self._get_user_place_storage()
                    if existing:
                        saved = await storage.async_update(
                            str(existing.get("place_id") or ""), changes
                        )
                    else:
                        saved = await storage.async_add(changes)
                except UserPlaceDuplicateError:
                    errors["base"] = "user_place_duplicate"
                except (HomeAssistantError, OSError, ValueError, KeyError):
                    errors["base"] = "user_place_save_failed"
                else:
                    self._selected_user_place = saved
                    return await self.async_step_user_place_selection()

        action_options = [
            selector.SelectOptionDict(value=USER_PLACE_ACTION_SAVE, label="Speichern"),
        ]
        if existing:
            action_options.append(
                selector.SelectOptionDict(value=USER_PLACE_ACTION_DELETE, label="Löschen")
            )
        action_options.append(
            selector.SelectOptionDict(value=USER_PLACE_ACTION_BACK, label="Zurück")
        )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_USER_PLACE_NAME,
                    default=str(existing.get("name") or ""),
                ): selector.TextSelector(),
                vol.Optional(
                    CONF_USER_PLACE_CATEGORY,
                    default=str(existing.get("category") or ""),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            "Arbeit",
                            "Einkaufen",
                            "Freizeit",
                            "Restaurant",
                            "Kunde",
                            "Familie",
                            "Sport",
                            "Parken",
                            "Übernachtung",
                        ],
                        custom_value=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(
                    CONF_USER_PLACE_DESCRIPTION,
                    default=str(existing.get("description") or ""),
                ): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                ),
                vol.Required(
                    CONF_USER_PLACE_LATITUDE,
                    default=existing.get("latitude", 0.0),
                ): vol.Coerce(float),
                vol.Required(
                    CONF_USER_PLACE_LONGITUDE,
                    default=existing.get("longitude", 0.0),
                ): vol.Coerce(float),
                vol.Required(
                    CONF_USER_PLACE_RADIUS,
                    default=existing.get("radius_m", DEFAULT_USER_PLACE_RADIUS_M),
                ): vol.All(vol.Coerce(int), vol.Range(min=10, max=5000)),
                vol.Optional(
                    CONF_USER_PLACE_ICON,
                    default=str(existing.get("icon") or ""),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=USER_PLACE_ICON_OPTIONS,
                        custom_value=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(
                    CONF_USER_PLACE_ACTION,
                    default=USER_PLACE_ACTION_SAVE,
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=action_options,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )

        return self.async_show_form(
            step_id="user_place_edit",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_user_charging_sites(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show custom charging-location navigation."""

        return self.async_show_menu(
            step_id="user_charging_sites",
            menu_options=[
                "user_charging_site_selection",
                "user_charging_site_new",
                "init",
            ],
        )

    async def async_step_user_charging_site_new(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Start creation of a custom charging location."""

        self._selected_user_charging_site = None
        self._selected_pending_charging_site = None
        return await self.async_step_user_charging_site_edit()

    async def async_step_user_charging_site_selection(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """List stored charging locations and show pending-location notice."""

        errors: dict[str, str] = {}
        charging_site_text = await self._async_get_charging_site_translations()

        try:
            await self._async_ensure_charging_site_storages()
            sites = await self._user_charging_site_storage.async_load()
            pending_sites = (
                await self._pending_charging_site_storage.async_load()
            )
        except (OSError, ValueError):
            sites = []
            pending_sites = []
            errors["base"] = "user_charging_sites_load_failed"

        if user_input is not None and not errors:
            selected_id = str(
                user_input[CONF_USER_CHARGING_SITE_SELECTION]
            )

            if selected_id == USER_CHARGING_SITE_BACK:
                return await self.async_step_user_charging_sites()

            if selected_id == USER_CHARGING_SITE_PENDING:
                return await self.async_step_pending_charging_sites()

            if selected_id == USER_CHARGING_SITE_NEW:
                self._selected_user_charging_site = None
                self._selected_pending_charging_site = None
                return await self.async_step_user_charging_site_edit()

            selected = next(
                (
                    site
                    for site in sites
                    if str(site.get("site_id")) == selected_id
                ),
                None,
            )
            if selected is None:
                errors["base"] = "user_charging_site_not_found"
            else:
                self._selected_user_charging_site = selected
                self._selected_pending_charging_site = None
                return await self.async_step_user_charging_site_edit()

        options: list[selector.SelectOptionDict] = [
            selector.SelectOptionDict(
                value=USER_CHARGING_SITE_BACK,
                label=charging_site_text["back"],
            )
        ]

        if pending_sites:
            options.append(
                selector.SelectOptionDict(
                    value=USER_CHARGING_SITE_PENDING,
                    label=charging_site_text["pending_locations"].format(
                        count=len(pending_sites)
                    ),
                )
            )

        options.append(
            selector.SelectOptionDict(
                value=USER_CHARGING_SITE_NEW,
                label=charging_site_text["new_location"],
            )
        )

        options.extend(
            selector.SelectOptionDict(
                value=str(site["site_id"]),
                label=self._format_user_charging_site_label(
                    site,
                    charging_site_text,
                ),
            )
            for site in sorted(
                sites,
                key=lambda item: str(item.get("name") or "").casefold(),
            )
        )

        step_id = "user_charging_site_selection"

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_USER_CHARGING_SITE_SELECTION,
                        default=USER_CHARGING_SITE_BACK,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={
                # Current Build 13+ placeholders.
                "stored_text": self._format_stored_site_count(
                    len(sites),
                    charging_site_text,
                ),
                "pending_text": self._format_pending_site_count(
                    len(pending_sites),
                    charging_site_text,
                ),
                # Backward compatibility for cached/older translations.
                "site_count": str(len(sites)),
                "pending_count": str(len(pending_sites)),
            },
        )

    async def async_step_user_charging_sites_pending_notice(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle the stored-location page when a pending notice is visible."""

        return await self.async_step_user_charging_site_selection(
            user_input
        )

    async def async_step_pending_charging_sites(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """List detected unknown charging locations separately."""

        errors: dict[str, str] = {}
        charging_site_text = await self._async_get_charging_site_translations()

        try:
            await self._async_ensure_charging_site_storages()
            pending_sites = (
                await self._pending_charging_site_storage.async_load()
            )
        except (OSError, ValueError):
            pending_sites = []
            errors["base"] = "user_charging_sites_load_failed"

        if not pending_sites and not errors:
            return await self.async_step_user_charging_site_selection()

        if user_input is not None and not errors:
            pending_id = str(
                user_input[CONF_USER_CHARGING_SITE_SELECTION]
            )
            if pending_id == USER_CHARGING_SITE_BACK:
                return await self.async_step_user_charging_site_selection()

            pending = next(
                (
                    site
                    for site in pending_sites
                    if str(site.get("site_id")) == pending_id
                ),
                None,
            )

            if pending is None:
                errors["base"] = "user_charging_site_not_found"
            else:
                self._selected_user_charging_site = None
                self._selected_pending_charging_site = pending
                return await self.async_step_user_charging_site_edit()

        options = [
            selector.SelectOptionDict(
                value=USER_CHARGING_SITE_BACK,
                label=charging_site_text["back"],
            ),
            *[
                selector.SelectOptionDict(
                    value=str(site["site_id"]),
                    label=str(
                        site.get("name")
                        or charging_site_text["unknown_location"]
                    ),
                )
                for site in pending_sites
            ],
        ]

        return self.async_show_form(
            step_id="pending_charging_sites",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_USER_CHARGING_SITE_SELECTION,
                        default=USER_CHARGING_SITE_BACK,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={
                "pending_count": str(len(pending_sites)),
            },
        )

    async def async_step_user_charging_site_edit(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Create or update a user-defined charging location."""

        await self._async_ensure_charging_site_storages()
        charging_site_text = await self._async_get_charging_site_translations()
        errors: dict[str, str] = {}

        existing = self._selected_user_charging_site
        pending = self._selected_pending_charging_site

        defaults: dict[str, Any] = {
            CONF_USER_CHARGING_SITE_NAME: "",
            CONF_USER_CHARGING_SITE_STREET: "",
            CONF_USER_CHARGING_SITE_HOUSE_NUMBER: "",
            CONF_USER_CHARGING_SITE_POSTCODE: "",
            CONF_USER_CHARGING_SITE_CITY: "",
            CONF_USER_CHARGING_SITE_COUNTRY: "",
            CONF_USER_CHARGING_SITE_POWER: 0.0,
            CONF_USER_CHARGING_SITE_CAPACITY: 0.0,
            CONF_USER_CHARGING_SITE_CONNECTORS: [],
            CONF_USER_CHARGING_SITE_LATITUDE: 0.0,
            CONF_USER_CHARGING_SITE_LONGITUDE: 0.0,
            CONF_USER_CHARGING_SITE_RADIUS: 50.0,
            CONF_USER_CHARGING_SITE_TYPE: "public",
            CONF_USER_CHARGING_SITE_OPERATOR: "",
            CONF_USER_CHARGING_SITE_NETWORK: "",
            CONF_USER_CHARGING_SITE_BRAND: "",
            CONF_USER_CHARGING_SITE_NOTES: "",
        }

        source = existing or pending
        if source is not None:
            (
                detected_street,
                detected_house_number,
                detected_postcode,
                detected_city,
                detected_country,
            ) = self._address_parts(source.get("address"))
            defaults.update(
                {
                    CONF_USER_CHARGING_SITE_NAME: (
                        source.get("name") or ""
                    ),
                    CONF_USER_CHARGING_SITE_STREET: (
                        source.get("street") or detected_street
                    ),
                    CONF_USER_CHARGING_SITE_HOUSE_NUMBER: (
                        source.get("house_number")
                        or detected_house_number
                    ),
                    CONF_USER_CHARGING_SITE_POSTCODE: (
                        source.get("postcode") or detected_postcode
                    ),
                    CONF_USER_CHARGING_SITE_CITY: (
                        source.get("city") or detected_city
                    ),
                    CONF_USER_CHARGING_SITE_COUNTRY: (
                        source.get("country") or detected_country
                    ),
                    CONF_USER_CHARGING_SITE_CONNECTORS: [
                        str(value)
                        for value in (source.get("connectors") or [])
                    ],
                    CONF_USER_CHARGING_SITE_LATITUDE: float(
                        source.get("latitude") or 0.0
                    ),
                    CONF_USER_CHARGING_SITE_LONGITUDE: float(
                        source.get("longitude") or 0.0
                    ),
                    CONF_USER_CHARGING_SITE_RADIUS: float(
                        source.get("radius") or 50.0
                    ),
                    CONF_USER_CHARGING_SITE_TYPE: (
                        source.get("type") or "public"
                    ),
                    CONF_USER_CHARGING_SITE_OPERATOR: (
                        source.get("operator") or ""
                    ),
                    CONF_USER_CHARGING_SITE_NETWORK: (
                        source.get("network") or ""
                    ),
                    CONF_USER_CHARGING_SITE_BRAND: (
                        source.get("brand") or ""
                    ),
                    CONF_USER_CHARGING_SITE_NOTES: (
                        source.get("notes") or ""
                    ),
                }
            )
            if source.get("power_kw"):
                defaults[CONF_USER_CHARGING_SITE_POWER] = float(
                    max(source["power_kw"])
                )
            if source.get("capacity"):
                defaults[CONF_USER_CHARGING_SITE_CAPACITY] = float(
                    max(source["capacity"])
                )

        if user_input is not None:
            action = str(
                user_input.get(CONF_USER_CHARGING_SITE_ACTION) or "save"
            )

            if action == "back":
                self._selected_user_charging_site = None
                self._selected_pending_charging_site = None
                return await self.async_step_user_charging_site_selection()

            if existing is not None and action == "delete":
                return await self.async_step_user_charging_site_delete()

            site_type = str(
                user_input[CONF_USER_CHARGING_SITE_TYPE]
            )
            site_name = str(
                user_input.get(CONF_USER_CHARGING_SITE_NAME) or ""
            ).strip()

            if not site_name:
                if site_type == "home":
                    site_name = charging_site_text["home"]
                elif site_type == "work":
                    site_name = charging_site_text["work"]
                else:
                    street = str(
                        user_input.get(
                            CONF_USER_CHARGING_SITE_STREET
                        ) or ""
                    ).strip()
                    house_number = str(
                        user_input.get(
                            CONF_USER_CHARGING_SITE_HOUSE_NUMBER
                        ) or ""
                    ).strip()
                    postcode = str(
                        user_input.get(
                            CONF_USER_CHARGING_SITE_POSTCODE
                        ) or ""
                    ).strip()
                    city = str(
                        user_input.get(
                            CONF_USER_CHARGING_SITE_CITY
                        ) or ""
                    ).strip()

                    street_line = " ".join(
                        value
                        for value in (street, house_number)
                        if value
                    )
                    city_line = " ".join(
                        value
                        for value in (postcode, city)
                        if value
                    )
                    site_name = ", ".join(
                        value
                        for value in (street_line, city_line)
                        if value
                    ) or charging_site_text["location"]

            site_data = {
                "name": site_name,
                "street": user_input.get(
                    CONF_USER_CHARGING_SITE_STREET
                ),
                "house_number": user_input.get(
                    CONF_USER_CHARGING_SITE_HOUSE_NUMBER
                ),
                "postcode": user_input.get(
                    CONF_USER_CHARGING_SITE_POSTCODE
                ),
                "city": user_input.get(
                    CONF_USER_CHARGING_SITE_CITY
                ),
                "country": user_input.get(
                    CONF_USER_CHARGING_SITE_COUNTRY
                ),
                "latitude": user_input[
                    CONF_USER_CHARGING_SITE_LATITUDE
                ],
                "longitude": user_input[
                    CONF_USER_CHARGING_SITE_LONGITUDE
                ],
                "radius": user_input[CONF_USER_CHARGING_SITE_RADIUS],
                "type": site_type,
                "power_kw": user_input.get(
                    CONF_USER_CHARGING_SITE_POWER
                ),
                "capacity": user_input.get(
                    CONF_USER_CHARGING_SITE_CAPACITY
                ),
                "connectors": user_input.get(
                    CONF_USER_CHARGING_SITE_CONNECTORS
                ),
                "operator": user_input.get(
                    CONF_USER_CHARGING_SITE_OPERATOR
                ),
                "network": user_input.get(
                    CONF_USER_CHARGING_SITE_NETWORK
                ),
                "brand": user_input.get(
                    CONF_USER_CHARGING_SITE_BRAND
                ),
                "notes": user_input.get(
                    CONF_USER_CHARGING_SITE_NOTES
                ),
            }

            try:
                if existing is None:
                    await self._user_charging_site_storage.async_add(
                        site_data
                    )
                else:
                    await self._user_charging_site_storage.async_update(
                        str(existing["site_id"]),
                        site_data,
                    )

                if pending is not None:
                    await self._pending_charging_site_storage.async_delete(
                        str(pending["id"])
                    )
            except (OSError, ValueError):
                errors["base"] = "user_charging_site_save_failed"
            else:
                self._selected_user_charging_site = None
                self._selected_pending_charging_site = None
                return await self.async_step_user_charging_site_selection()

        schema_fields: dict[Any, Any] = {
            vol.Optional(
                CONF_USER_CHARGING_SITE_NAME,
                default=defaults[CONF_USER_CHARGING_SITE_NAME],
            ): selector.TextSelector(),
            vol.Optional(
                CONF_USER_CHARGING_SITE_STREET,
                default=defaults[CONF_USER_CHARGING_SITE_STREET],
            ): selector.TextSelector(),
            vol.Optional(
                CONF_USER_CHARGING_SITE_HOUSE_NUMBER,
                default=defaults[
                    CONF_USER_CHARGING_SITE_HOUSE_NUMBER
                ],
            ): selector.TextSelector(),
            vol.Optional(
                CONF_USER_CHARGING_SITE_POSTCODE,
                default=defaults[CONF_USER_CHARGING_SITE_POSTCODE],
            ): selector.TextSelector(),
            vol.Optional(
                CONF_USER_CHARGING_SITE_CITY,
                default=defaults[CONF_USER_CHARGING_SITE_CITY],
            ): selector.TextSelector(),
            vol.Optional(
                CONF_USER_CHARGING_SITE_COUNTRY,
                default=defaults[CONF_USER_CHARGING_SITE_COUNTRY],
            ): selector.TextSelector(),
            vol.Required(
                CONF_USER_CHARGING_SITE_LATITUDE,
                default=defaults[CONF_USER_CHARGING_SITE_LATITUDE],
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=-90,
                    max=90,
                    step="any",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_USER_CHARGING_SITE_LONGITUDE,
                default=defaults[CONF_USER_CHARGING_SITE_LONGITUDE],
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=-180,
                    max=180,
                    step="any",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_USER_CHARGING_SITE_RADIUS,
                default=defaults[CONF_USER_CHARGING_SITE_RADIUS],
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=5,
                    max=5000,
                    step=5,
                    unit_of_measurement="m",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_USER_CHARGING_SITE_TYPE,
                default=defaults[CONF_USER_CHARGING_SITE_TYPE],
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(
                            value="public",
                            label=charging_site_text["public"],
                        ),
                        selector.SelectOptionDict(
                            value="private",
                            label=charging_site_text["private"],
                        ),
                        selector.SelectOptionDict(
                            value="home",
                            label=charging_site_text["home"],
                        ),
                        selector.SelectOptionDict(
                            value="work",
                            label=charging_site_text["work"],
                        ),
                        selector.SelectOptionDict(
                            value="dealer",
                            label=charging_site_text["dealer"],
                        ),
                        selector.SelectOptionDict(
                            value="hotel",
                            label=charging_site_text["hotel"],
                        ),
                        selector.SelectOptionDict(
                            value="other",
                            label=charging_site_text["other"],
                        ),
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_USER_CHARGING_SITE_OPERATOR,
                default=defaults[CONF_USER_CHARGING_SITE_OPERATOR],
            ): selector.TextSelector(),
            vol.Optional(
                CONF_USER_CHARGING_SITE_NETWORK,
                default=defaults[CONF_USER_CHARGING_SITE_NETWORK],
            ): selector.TextSelector(),
            vol.Optional(
                CONF_USER_CHARGING_SITE_BRAND,
                default=defaults[CONF_USER_CHARGING_SITE_BRAND],
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        "Allego",
                        "Aral pulse",
                        "BP Pulse",
                        "ChargePoint",
                        "Electra",
                        "EnBW",
                        "E.ON Drive",
                        "evpass",
                        "Fastned",
                        "GOFAST",
                        "IONITY",
                        "MOVE",
                        "Shell Recharge",
                        "Swisscharge",
                        "Tesla",
                    ],
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    sort=True,
                )
            ),
            vol.Optional(
                CONF_USER_CHARGING_SITE_NOTES,
                default=defaults[CONF_USER_CHARGING_SITE_NOTES],
            ): selector.TextSelector(
                selector.TextSelectorConfig(
                    multiline=True,
                )
            ),
        }

        schema_fields[
            vol.Optional(
                CONF_USER_CHARGING_SITE_POWER,
                default=defaults[CONF_USER_CHARGING_SITE_POWER],
            )
        ] = selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0,
                max=1000,
                step="any",
                unit_of_measurement="kW",
                mode=selector.NumberSelectorMode.BOX,
            )
        )

        schema_fields[
            vol.Optional(
                CONF_USER_CHARGING_SITE_CAPACITY,
                default=defaults[CONF_USER_CHARGING_SITE_CAPACITY],
            )
        ] = selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0,
                max=1000,
                step=1,
                mode=selector.NumberSelectorMode.BOX,
            )
        )

        schema_fields[
            vol.Optional(
                CONF_USER_CHARGING_SITE_CONNECTORS,
                default=defaults[CONF_USER_CHARGING_SITE_CONNECTORS],
            )
        ] = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[
                    selector.SelectOptionDict(
                        value="CCS",
                        label="CCS (Combo 2)",
                    ),
                    selector.SelectOptionDict(
                        value="Type2",
                        label="Type 2 / Mennekes (AC)",
                    ),
                    selector.SelectOptionDict(
                        value="CHAdeMO",
                        label="CHAdeMO",
                    ),
                    selector.SelectOptionDict(
                        value="NACS",
                        label="NACS (Tesla)",
                    ),
                    selector.SelectOptionDict(
                        value="TeslaSupercharger",
                        label="Tesla Supercharger",
                    ),
                    selector.SelectOptionDict(
                        value="TeslaDestination",
                        label="Tesla Destination",
                    ),
                    selector.SelectOptionDict(
                        value="Type1",
                        label="Type 1 / J1772 (AC)",
                    ),
                    selector.SelectOptionDict(
                        value="CEE_Red",
                        label="CEE rot",
                    ),
                    selector.SelectOptionDict(
                        value="CEE_Blue",
                        label="CEE blau",
                    ),
                    selector.SelectOptionDict(
                        value="Schuko",
                        label="Schuko",
                    ),
                    selector.SelectOptionDict(
                        value="GBT_DC",
                        label="GB/T DC",
                    ),
                    selector.SelectOptionDict(
                        value="GBT_AC",
                        label="GB/T AC",
                    ),
                    selector.SelectOptionDict(
                        value="Other",
                        label=charging_site_text["other"],
                    ),
                ],
                multiple=True,
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )

        action_options = [
            selector.SelectOptionDict(
                value="save",
                label=charging_site_text["save"],
            ),
            selector.SelectOptionDict(
                value="back",
                label=charging_site_text["back"],
            ),
        ]
        if existing is not None:
            action_options.insert(
                1,
                selector.SelectOptionDict(
                    value="delete",
                    label=charging_site_text["delete"],
                ),
            )

        schema_fields[
            vol.Required(
                CONF_USER_CHARGING_SITE_ACTION,
                default="save",
            )
        ] = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=action_options,
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )

        return self.async_show_form(
            step_id="user_charging_site_edit",
            data_schema=vol.Schema(schema_fields),
            errors=errors,
            description_placeholders={
                "mode": (
                    "detected"
                    if pending is not None
                    else "edit"
                    if existing is not None
                    else "new"
                ),
            },
        )

    async def async_step_user_charging_site_delete(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Delete the selected user-defined charging location."""

        await self._async_ensure_charging_site_storages()
        existing = self._selected_user_charging_site

        if existing is None:
            return await self.async_step_user_charging_site_selection()

        if user_input is not None:
            await self._user_charging_site_storage.async_delete(
                str(existing["site_id"])
            )
            self._selected_user_charging_site = None
            return await self.async_step_user_charging_site_selection()

        return self.async_show_form(
            step_id="user_charging_site_delete",
            data_schema=vol.Schema({}),
            description_placeholders={
                "name": str(existing.get("name") or ""),
            },
        )

    @staticmethod
    def _address_parts(
        address: Any,
    ) -> tuple[str, str, str, str, str]:
        """Extract address fields from reverse-geocoding metadata."""

        if not isinstance(address, dict):
            return "", "", "", "", ""

        street = (
            address.get("road")
            or address.get("street")
            or address.get("pedestrian")
            or address.get("footway")
            or ""
        )
        house_number = address.get("house_number") or ""
        postcode = address.get("postcode") or ""
        city = (
            address.get("city")
            or address.get("town")
            or address.get("village")
            or address.get("municipality")
            or address.get("hamlet")
            or ""
        )
        country = (
            address.get("country_code")
            or address.get("country")
            or ""
        )

        return (
            str(street).strip(),
            str(house_number).strip(),
            str(postcode).strip(),
            str(city).strip(),
            str(country).strip().upper(),
        )

    @staticmethod
    def _format_user_charging_site_label(
        site: dict[str, Any],
        translations: dict[str, str],
    ) -> str:
        """Return a compact one-line label for a stored charging location."""

        site_type = str(site.get("type") or "public")
        type_labels = {
            "public": translations["public"],
            "private": translations["private"],
            "home": translations["home"],
            "work": translations["work"],
            "dealer": translations["dealer"],
            "hotel": translations["hotel"],
            "other": translations["other"],
            "custom": translations["custom"],
        }
        type_label = type_labels.get(site_type, site_type)

        name = str(site.get("name") or "").strip()
        provider = str(
            site.get("brand")
            or site.get("network")
            or site.get("operator")
            or ""
        ).strip()
        street = str(site.get("street") or "").strip()
        house_number = str(site.get("house_number") or "").strip()
        postcode = str(site.get("postcode") or "").strip()
        city = str(site.get("city") or "").strip()

        street_line = " ".join(
            value
            for value in (street, house_number)
            if value
        )
        city_line = city or postcode
        address_fallback = ", ".join(
            value
            for value in (
                street_line,
                " ".join(
                    value
                    for value in (postcode, city)
                    if value
                ),
            )
            if value
        )

        parts: list[str]
        if site_type == "home":
            parts = [type_label, street_line, city_line]
        elif site_type == "work":
            work_names = {
                translations["work"].casefold(),
                "work",
                "arbeitsplatz",
                "arbeit",
            }
            work_name = name if name.casefold() not in work_names else ""
            parts = [
                type_label,
                work_name or street_line,
                city_line,
            ]
        else:
            parts = [
                name or address_fallback or translations["location"],
                provider,
                type_label,
            ]

        result: list[str] = []
        seen: set[str] = set()
        for part in parts:
            value = str(part or "").strip()
            key = value.casefold()
            if value and key not in seen:
                result.append(value)
                seen.add(key)

        return " · ".join(result) or translations["location"]

    @staticmethod
    def _format_pending_site_count(
        count: int,
        translations: dict[str, str],
    ) -> str:
        """Return translated pending-site information."""

        if count == 1:
            return translations["pending_one"]
        if count > 1:
            return translations["pending_many"].format(count=count)
        return ""

    @staticmethod
    def _format_stored_site_count(
        count: int,
        translations: dict[str, str],
    ) -> str:
        """Return translated stored-site information."""

        if count == 1:
            return translations["stored_one"]
        return translations["stored_many"].format(count=count)

    async def async_step_charging_site_database(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show charging-location database navigation."""

        return self.async_show_menu(
            step_id="charging_site_database",
            menu_options=[
                "download_charging_sites",
                "import_charging_sites",
                "init",
            ],
        )

    async def async_step_import_charging_sites(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Upload and import a charging-site database."""

        errors: dict[str, str] = {}

        if user_input is not None:
            uploaded_file_id = user_input[CONF_CHARGING_SITE_FILE]

            try:
                with process_uploaded_file(
                    self.hass,
                    uploaded_file_id,
                ) as uploaded_path:
                    _, _, active_lookup = (
                        await async_import_charging_site_database(
                            self.hass,
                            uploaded_path,
                        )
                    )
            except (HomeAssistantError, OSError, ValueError):
                errors["base"] = "invalid_charging_site_database"
            else:
                self._import_result = {
                    "searchable_sites": str(
                        active_lookup.searchable_site_count
                    ),
                    "index_cells": str(
                        active_lookup.index_cell_count
                    ),
                }
                return await self.async_step_import_charging_sites_success()

        return self.async_show_form(
            step_id="import_charging_sites",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CHARGING_SITE_FILE
                    ): selector.FileSelector(
                        selector.FileSelectorConfig(
                            accept=".json,application/json"
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={
                "github_url": (
                    "https://github.com/weberdomi-ctrl/ford-triplog/tree/main/charging_sites"
                ),
            },
        )

    async def async_step_import_charging_sites_success(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the successful charging-site import result."""

        if user_input is not None:
            return await self.async_step_charging_site_database()

        return self.async_show_form(
            step_id="import_charging_sites_success",
            data_schema=vol.Schema({}),
            description_placeholders=self._import_result,
        )


    async def async_step_download_charging_sites(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Select and start an OpenStreetMap charging-site download."""

        errors: dict[str, str] = {}

        if user_input is not None:
            selected_country = str(
                user_input.get(CONF_CHARGING_SITE_COUNTRY) or ""
            ).strip()

            if selected_country == CHARGING_SITE_DATABASE_BACK:
                return await self.async_step_charging_site_database()

            progress_manager = self.hass.data[DOMAIN]["progress_manager"]

            if progress_manager.is_running:
                errors["base"] = "charging_site_download_in_progress"
            else:
                self._download_country_code = selected_country.upper()
                self._download_error = None
                self._download_result = {}
                self._download_started = perf_counter()

                self._download_task = self.hass.async_create_task(
                    self._async_run_charging_site_download(
                        self._download_country_code,
                    ),
                    "ford_triplog_download_charging_sites",
                )

                return await self.async_step_download_charging_sites_progress()

        country_options = [
            selector.SelectOptionDict(
                value=CHARGING_SITE_DATABASE_BACK,
                label=await self._selection_back_label(),
            ),
            *[
                selector.SelectOptionDict(
                value=country_code,
                label=f"{country['name']} ({country_code})",
            )
                for country_code, country in COUNTRIES.items()
            ],
        ]

        default_country = self._download_country_code

        if not default_country:
            home_assistant_country = (
                str(self.hass.config.country or "")
                .strip()
                .upper()
            )

            # Home Assistant normally uses ISO 3166-1 alpha-2.
            # Accept UK as a defensive alias for the official GB code.
            if home_assistant_country == "UK":
                home_assistant_country = "GB"

            default_country = (
                home_assistant_country
                if home_assistant_country in COUNTRIES
                else "CH"
            )

        return self.async_show_form(
            step_id="download_charging_sites",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CHARGING_SITE_COUNTRY,
                        default=default_country,
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=country_options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def _async_run_charging_site_download(
        self,
        country_code: str,
    ) -> None:
        """Run and monitor a charging-site download in the background."""

        progress_manager = self.hass.data[DOMAIN]["progress_manager"]

        download_task = self.hass.async_create_task(
            async_download_charging_database(
                self.hass,
                country_code,
            ),
            f"ford_triplog_build_charging_sites_{country_code.lower()}",
        )

        try:
            while not download_task.done():
                status = progress_manager.get_status()
                self.async_update_progress(
                    max(
                        0.0,
                        min(
                            1.0,
                            float(status.get("progress", 0)) / 100.0,
                        ),
                    )
                )
                await asyncio.sleep(0.5)

            build_result, backup_path, active_lookup = await download_task
        except asyncio.CancelledError:
            # Closing the options dialog cancels the progress monitor.
            # The actual database task may still finish in the background.
            raise
        except (HomeAssistantError, OSError, RuntimeError, ValueError):
            self._download_error = "charging_site_download_failed"
            return

        self.async_update_progress(1.0)

        duration_seconds = (
            perf_counter() - self._download_started
            if self._download_started is not None
            else progress_manager.get_status().get("elapsed_seconds", 0.0)
        )
        database_size_mib = (
            build_result.output_file.stat().st_size
            / (1024 * 1024)
        )

        persisted_options = dict(self._config_entry.options)
        persisted_options[CONF_CHARGING_SITE_COUNTRY] = (
            build_result.country_code
        )
        self.hass.config_entries.async_update_entry(
            self._config_entry,
            options=persisted_options,
        )
        self._options[CONF_CHARGING_SITE_COUNTRY] = (
            build_result.country_code
        )
        self._download_country_code = build_result.country_code

        self._download_result = {
            "country": build_result.country_name,
            "country_code": build_result.country_code,
            "downloaded_elements": self._format_count(
                build_result.downloaded_elements
            ),
            "normalized_stations": self._format_count(
                build_result.normalized_stations
            ),
            "searchable_sites": self._format_count(
                active_lookup.searchable_site_count
            ),
            "index_cells": self._format_count(
                active_lookup.index_cell_count
            ),
            "skipped_elements": self._format_count(
                build_result.skipped_elements
            ),
            "database_size": f"{database_size_mib:.2f} MiB",
            "duration": f"{float(duration_seconds):.1f} s",
            "backup_status": (
                "yes" if backup_path is not None else "no"
            ),
        }

    async def async_step_download_charging_sites_progress(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show live progress while the database is being generated."""

        if self._download_task is None:
            return await self.async_step_download_charging_sites()

        if self._download_task.done():
            return self.async_show_progress_done(
                next_step_id="download_charging_sites_result",
            )

        status = self.hass.data[DOMAIN]["progress_manager"].get_status()

        return self.async_show_progress(
            step_id="download_charging_sites_progress",
            progress_action="download_charging_sites",
            progress_task=self._download_task,
            description_placeholders={
                "country_code": self._download_country_code or "",
                "stage": str(status.get("title") or ""),
                "message": str(status.get("message") or ""),
                "step": str(status.get("step", 0)),
                "total_steps": str(status.get("total_steps", 6)),
                "progress": str(status.get("progress", 0)),
                "elapsed": f"{float(status.get('elapsed_seconds', 0.0)):.1f}",
                "progress_log": self._format_progress_log(
                    status.get("log", []),
                    await self._async_get_charging_site_translations(),
                ),
            },
        )

    async def async_step_download_charging_sites_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Route the completed background task to success or retry."""

        if self._download_task is not None:
            try:
                self._download_task.result()
            except asyncio.CancelledError:
                self._download_error = "charging_site_download_failed"
            except Exception:
                self._download_error = "charging_site_download_failed"

        self._download_task = None

        if self._download_error is not None:
            error_key = self._download_error
            self._download_error = None

            country_options = [
                selector.SelectOptionDict(
                    value=CHARGING_SITE_DATABASE_BACK,
                    label=await self._selection_back_label(),
                ),
                *[
                    selector.SelectOptionDict(
                        value=country_code,
                        label=f"{country['name']} ({country_code})",
                    )
                    for country_code, country in COUNTRIES.items()
                ],
            ]

            return self.async_show_form(
                step_id="download_charging_sites",
                data_schema=vol.Schema(
                    {
                        vol.Required(
                            CONF_CHARGING_SITE_COUNTRY,
                            default=self._download_country_code or "CH",
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=country_options,
                                mode=selector.SelectSelectorMode.DROPDOWN,
                            )
                        )
                    }
                ),
                errors={"base": error_key},
            )

        return await self.async_step_download_charging_sites_success()

    async def async_step_download_charging_sites_success(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show the successful OpenStreetMap download result."""

        if user_input is not None:
            return await self.async_step_charging_site_database()

        return self.async_show_form(
            step_id="download_charging_sites_success",
            data_schema=vol.Schema({}),
            description_placeholders=self._download_result,
        )


    @staticmethod
    def _format_count(value: int) -> str:
        """Format an integer for readable result placeholders."""

        return f"{value:,}".replace(",", "'")

    @staticmethod
    def _format_progress_log(
        entries: list[dict[str, Any]] | Any,
        translations: dict[str, str],
    ) -> str:
        """Format structured progress entries for the options dialog."""

        if not isinstance(entries, list) or not entries:
            return translations["no_progress"]

        lines: list[str] = []

        for entry in entries:
            if not isinstance(entry, dict):
                continue

            title = str(entry.get("title") or "").strip()
            message = str(entry.get("message") or "").strip()
            level = str(entry.get("level") or "info").strip().lower()
            step = entry.get("step")
            total_steps = entry.get("total_steps")
            elapsed = entry.get("elapsed_seconds")

            prefix = {
                "success": "✓",
                "warning": "!",
                "error": "✗",
            }.get(level, "•")

            step_text = ""
            if isinstance(step, int) and isinstance(total_steps, int):
                if total_steps > 0:
                    step_text = (
                        f"{translations['step']} {step}/{total_steps}: "
                    )

            text = message or title
            if title and message and title != message:
                text = f"{title} – {message}"

            if not text:
                continue

            elapsed_text = ""
            if isinstance(elapsed, (int, float)):
                elapsed_text = f" ({float(elapsed):.1f} s)"

            lines.append(
                f"{prefix} {step_text}{text}{elapsed_text}"
            )

        return "\n".join(lines) or translations["no_progress"]


    def _build_options_schema(self) -> vol.Schema:
        """Return options schema."""

        return vol.Schema(
            {
                vol.Optional(CONF_SMART_TRIP): bool,

                vol.Optional(CONF_SMART_TRIP_TIMEOUT): int,

                vol.Optional(
                    CONF_CHARGING_SITE_COUNTRY,
                    default=self._options.get(
                        CONF_CHARGING_SITE_COUNTRY,
                        "CH",
                    ),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(
                                value=country_code,
                                label=(
                                    f"{country['name']} ({country_code})"
                                ),
                            )
                            for country_code, country
                            in sorted(COUNTRIES.items())
                        ],
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),

                vol.Optional(
                    CONF_BATTERY_CAPACITY,
                    default=self._options.get(
                        CONF_BATTERY_CAPACITY,
                        DEFAULT_BATTERY_CAPACITY_KWH,
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=250,
                        step=1,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),

                vol.Optional(
                    CONF_JOURNEY_HOME_ZONE,
                    default=self._options.get(
                        CONF_JOURNEY_HOME_ZONE,
                        DEFAULT_JOURNEY_HOME_ZONE,
                    ),
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        domain="zone",
                    )
                ),

                vol.Optional(
                    CONF_HOME_TARIFF_ENABLED,
                    default=self._options.get(
                        CONF_HOME_TARIFF_ENABLED,
                        False,
                    ),
                ): selector.BooleanSelector(),

                vol.Optional(
                    CONF_HOME_TARIFF_CURRENCY,
                    default=self._options.get(
                        CONF_HOME_TARIFF_CURRENCY,
                        "CHF",
                    ),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            "CHF",
                            "EUR",
                            "GBP",
                            "USD",
                        ],
                        custom_value=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),


                vol.Optional(
                    CONF_JOURNEY_HOME_TIMEOUT,
                    default=self._options.get(
                        CONF_JOURNEY_HOME_TIMEOUT,
                        DEFAULT_JOURNEY_HOME_TIMEOUT,
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0,
                        max=120,
                        step=1,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),

                vol.Optional(
                    CONF_JOURNEY_MAX_GAP_HOURS,
                    default=self._options.get(
                        CONF_JOURNEY_MAX_GAP_HOURS,
                        DEFAULT_JOURNEY_MAX_GAP_HOURS,
                    ),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=72,
                        step=1,
                        unit_of_measurement="h",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
            }
        )


#
# End of configuration flow.
#
