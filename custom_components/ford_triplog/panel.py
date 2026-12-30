"""Home Assistant sidebar and archive access for Ford Triplog."""

from asyncio import Lock
from datetime import date, timedelta
from math import isfinite
import hashlib
import logging
from pathlib import Path

import voluptuous as vol
from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.zone import async_active_zone
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .charging_duration import charging_duration_seconds
from .const import BUILD, CONF_ODOMETER, CONF_SOC, CONF_TRACKER, DOMAIN
from .coordinator_charge_power import charge_power_value, summarize_charge_power
from .journey import build_pause_id
from .location_label import short_location
from .ocr_client import FordTriplogOCRError
from .receipt_values import (
    async_apply_receipt_values,
    ocr_client,
    ocr_enabled,
    receipt_proposal,
)
from .route_history import async_build_route_feature_collection
from .repairs import RepairError, TripRepairs
from .utils import format_address_short

_PANEL_PATH = "ford-triplog-logbook"
_LOGGER = logging.getLogger(__name__)

_SCRIPT_PATH = "/ford_triplog/logbook.js"
_API_REGISTERED = "_logbook_api_registered"


def _ocr_enabled(hass, entry_id) -> bool:
    entry = hass.config_entries.async_get_entry(entry_id) if entry_id else None
    return entry is not None and ocr_enabled(entry)


def _vehicles(hass):
    return {
        entry.entry_id: entry.title
        for entry in hass.config_entries.async_entries(DOMAIN)
        if "charge_manager" in hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    }


def _vehicle_picture_entity(hass, config):
    """Return an entity whose entity_picture shows the vehicle, if any.

    Prefers an image entity on the same device as the vehicle's source
    entities (for example FordPass' vehicle image), then a source entity
    that has its own entity_picture.
    """
    if not isinstance(config, dict):
        return None
    registry = er.async_get(hass)
    sources = [config.get(key) for key in (CONF_TRACKER, CONF_ODOMETER, CONF_SOC)]
    for entity_id in filter(None, sources):
        entry = registry.async_get(entity_id)
        if entry is None or entry.device_id is None:
            continue
        images = sorted(
            (
                item.entity_id
                for item in er.async_entries_for_device(registry, entry.device_id)
                if item.domain == "image" and item.disabled_by is None
            ),
            key=lambda image_id: "vehicle" not in image_id,
        )
        if images:
            return images[0]
    for entity_id in filter(None, sources):
        state = hass.states.get(entity_id)
        if state is not None and state.attributes.get("entity_picture"):
            return entity_id
    return None



def _zone_name(hass: HomeAssistant, latitude, longitude) -> str | None:
    """Return the name of the active Home Assistant zone at a point.

    Passive zones are ignored, like for device trackers. Computed when the
    panel is shown, so zones created later also label older trips.
    """
    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError):
        return None
    zone_state = async_active_zone(hass, lat, lon)
    return zone_state.name if zone_state is not None else None

def _in_home_zone(hass: HomeAssistant, latitude, longitude) -> bool:
    """Whether a point lies in Home Assistant's home zone (zone.home)."""
    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError):
        return False
    zone_state = async_active_zone(hass, lat, lon)
    return zone_state is not None and zone_state.entity_id == "zone.home"


def _iso(value) -> str | None:
    parsed = _timestamp(value)
    return parsed.isoformat() if parsed else None


def _transfer_seconds(charge, start, stop) -> int | None:
    """Charging time without pauses, the same as in history and statistics."""
    if not start or not stop:
        return None
    if charge.pause_started_at:
        # The pause until unplugging is still open and not in the total yet.
        paused = charge.pause_duration_seconds or 0
        return max(0, int((stop - start).total_seconds() - paused))
    # When the session is finished, the total includes the time from the end
    # of charging until unplugging: measure from the whole plug session.
    return charging_duration_seconds({
        "start_time": charge.start_time,
        "end_time": charge.end_time,
        "completion_time": charge.completion_time,
        "detected_end_time": charge.detected_end_time,
        "pause_duration_seconds": charge.pause_duration_seconds,
    })


def _charge_details(charge) -> dict:
    """Fields for the expandable charge details in the panel."""
    start = _timestamp(charge.start_time)
    # FordPass may set the end to the plug-out time; the end of the energy
    # transfer (completion) is the better "charging stopped" time.
    completion = _timestamp(charge.completion_time)
    end = _timestamp(charge.end_time)
    stop = completion or end
    if completion and end and completion > end:
        stop = end
    plugged_out = end if end and stop and (end - stop).total_seconds() >= 300 else None
    address = charge.start_address
    if isinstance(address, dict):
        address = address.get("display_name") or format_address_short(address)
    providers = []
    for value in (
        charge.charging_site_operator,
        charge.charging_site_brand,
        charge.charging_site_network,
    ):
        if value and value not in providers and value != charge.charging_site_name:
            providers.append(value)
    energy_charged = charge.energy_added_kwh
    return {
        "end_time": stop.isoformat() if stop else None,
        "plug_out_time": plugged_out.isoformat() if plugged_out else None,
        # Time with energy transfer, without pauses.
        "duration_seconds": _transfer_seconds(charge, start, stop),
        # A pause is an interruption when charging went on afterwards; the
        # last one (until unplugging) is not. Older charges have no resumes.
        "resume_count": max(
            0,
            int(charge.charging_resume_count or 0),
            int(charge.pause_count or 0) - 1,
        ),
        "start_soc": charge.start_soc,
        "end_soc": charge.end_soc,
        "soc_added": (
            round(charge.end_soc - charge.start_soc, 1)
            if charge.start_soc is not None and charge.end_soc is not None
            else None
        ),
        "charging_type": charge.charging_type,
        "site_name": charge.charging_site_name,
        "provider": " · ".join(providers) or None,
        "address": address if isinstance(address, str) else None,
        "energy_added_kwh": energy_charged,
        "energy_source": charge.energy_source,
        "energy_billed_kwh": charge.energy_billed_kwh,
        "charging_loss_percent": charge.charging_loss_percent,
        "price_per_kwh": charge.effective_price_per_kwh,
    }


def _live_power(hass: HomeAssistant, coordinator) -> float | None:
    """Return the current charging power in kW, if the sensor exists."""
    entity_id = getattr(coordinator, "charge_power_entity", None)
    if not entity_id:
        return None
    return charge_power_value(hass.states.get(entity_id))


def _live_power_curve(coordinator):
    getter = getattr(coordinator, "charge_power_live_curve", None)
    return getter() if callable(getter) else None


def _timestamp(value):
    try:
        parsed = dt_util.parse_datetime(value or "")
    except (TypeError, ValueError):
        return None
    if parsed is not None and parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt_util.UTC)
    return parsed


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/logbook",
    vol.Optional("entry_id"): str,
    vol.Optional("date"): str,
})
@websocket_api.async_response
async def async_logbook(hass, connection, msg):
    """Return selectable vehicles and one day's archived entries."""
    vehicles = _vehicles(hass)
    entry_id = msg.get("entry_id")
    if entry_id is not None and entry_id not in vehicles:
        connection.send_error(msg["id"], "not_found", "Vehicle is unavailable")
        return
    try:
        selected_date = date.fromisoformat(msg.get("date", dt_util.now().date().isoformat()))
    except ValueError:
        connection.send_error(msg["id"], "invalid_format", "Invalid date")
        return
    entry_id = entry_id or next(iter(vehicles), None)
    rows = []
    journeys = []
    # Compact trip addresses by trip_id, used as fallback labels for journeys.
    trip_locations: dict[str, tuple[str | None, str | None]] = {}

    def item_location(item, endpoint):
        if item is None:
            return None
        start, end = trip_locations.get(item.item_id, (None, None))
        fallback = start if endpoint == "start" else end
        return short_location(getattr(item, f"{endpoint}_location", None), fallback)

    if entry_id:
        runtime = hass.data[DOMAIN][entry_id]

        def add_row(kind, start_time, **details):
            start = _timestamp(start_time)
            if start and dt_util.as_local(start).date() == selected_date:
                rows.append((start.timestamp(), {
                    "type": kind, "start_time": start.isoformat(), **details,
                }))

        for trip in await runtime["history"].get_all_trips():
            details = {
                key: trip.get(key)
                for key in (
                    "trip_id", "end_time", "distance_km", "duration_seconds",
                    "energy_used_kwh", "consumption_kwh_100km", "average_speed_kmh",
                    "start_soc", "end_soc", "soc_used", "soc_recovered",
                    "start_outside_temp_c", "end_outside_temp_c",
                    "avg_outside_temp_c", "outside_temp_change_c",
                    "start_elevation_m", "end_elevation_m", "elevation_change_m",
                    "preconditioned",
                    "preconditioning_minutes", "preconditioning_on_grid",
                    "start_plug_connected", "unplugged_minutes_before_start",
                )
            }
            end = _timestamp(details["end_time"])
            details["end_time"] = end.isoformat() if end else None
            for endpoint in ("start", "end"):
                address = trip.get(f"{endpoint}_address")
                if isinstance(address, dict):
                    address = address.get("display_name") or format_address_short(address)
                details[f"{endpoint}_location"] = short_location(
                    address if isinstance(address, str) else None
                )
                details[f"{endpoint}_zone"] = _zone_name(
                    hass,
                    trip.get(f"{endpoint}_latitude"),
                    trip.get(f"{endpoint}_longitude"),
                )
            if details["trip_id"]:
                trip_locations[details["trip_id"]] = (
                    details["start_location"], details["end_location"],
                )
            add_row("trip", trip.get("start_time"), **details)

        receipts_by_charge = {}
        for receipt in await runtime["receipt_storage"].async_list():
            if receipt.get("target_type") == "charge" and receipt.get("target_id") and receipt.get("receipt_id"):
                receipts_by_charge.setdefault(receipt["target_id"], []).append({
                    "id": receipt["receipt_id"],
                    "name": receipt.get("original_filename") or receipt.get("filename") or receipt["receipt_id"],
                })

        coordinator = runtime.get("coordinator")
        database = getattr(getattr(coordinator, "storage", None), "database", None)
        power_summaries = (
            await database.load_charge_power_summaries() if database else {}
        )
        for charge in await runtime["charge_manager"].async_get_charges():
            power = power_summaries.get(charge.charge_id) or {}
            add_row(
                "charge", charge.start_time,
                charge_id=charge.charge_id,
                receipts=receipts_by_charge.get(charge.charge_id, []),
                location=charge.manual_location,
                detected_location=charge.charging_site_name,
                note=charge.notes,
                energy_kwh=charge.energy_billed_kwh
                if charge.energy_billed_kwh is not None else charge.energy_added_kwh,
                cost_total=charge.cost_total,
                currency=charge.currency,
                power_peak_kw=power.get("power_peak_kw"),
                power_average_kw=power.get("power_average_kw"),
                power_energy_kwh=power.get("power_energy_kwh"),
                has_power_curve=bool(power.get("power_sample_count")),
                **_charge_details(charge),
            )

        # A charge in progress is not in the history yet; show it live.
        current = getattr(runtime.get("coordinator"), "current_charge", None)
        if current is not None and current.start_time and not current.end_time and not any(
            row.get("charge_id") == current.charge_id for _, row in rows
        ):
            add_row(
                "charge", current.start_time,
                live=True,
                location=current.manual_location,
                detected_location=current.charging_site_name,
                start_soc=current.start_soc,
                current_soc=current.last_live_charging_soc,
                energy_kwh=current.charger_energy_output_kwh,
                charging_type=current.charging_type,
                charge_id=current.charge_id,
                power_kw=_live_power(hass, runtime.get("coordinator")),
                has_power_curve=bool(_live_power_curve(runtime.get("coordinator"))),
            )

        for journey in await runtime["journey_storage"].get_all_journeys():
            summary = None
            if str(journey.date) == selected_date.isoformat():
                summary = {
                    key: getattr(journey, key)
                    for key in (
                        "trip_count", "charge_count", "distance_km",
                        "total_duration_seconds", "driving_duration_seconds",
                        "energy_used_kwh", "energy_charged_kwh",
                    )
                }
                for endpoint, index in (("start", 0), ("end", -1)):
                    timestamp = _timestamp(getattr(journey, f"{endpoint}_time"))
                    summary[f"{endpoint}_time"] = timestamp.isoformat() if timestamp else None
                    address = getattr(journey, f"{endpoint}_address")
                    if isinstance(address, dict):
                        address = address.get("display_name") or format_address_short(address)
                    item = journey.items[index] if journey.items else None
                    summary[f"{endpoint}_location"] = (
                        item_location(item, endpoint) or short_location(address)
                    )
                summary["journey_id"] = journey.journey_id
                summary["has_trips"] = bool(journey.trip_ids)
                summary["stages"] = []
                journeys.append(summary)
            for index, current in enumerate(journey.items):
                if summary is not None:
                    timestamp = _timestamp(current.start_time)
                    summary["stages"].append({
                        "type": current.item_type,
                        "time": timestamp.isoformat() if timestamp else None,
                        "location": item_location(
                            current, "start" if current.item_type == "charge" else "end"
                        ),
                    })
                if index + 1 == len(journey.items):
                    continue
                following = journey.items[index + 1]
                start = _timestamp(current.end_time)
                end = _timestamp(following.start_time)
                if not start or not end or end <= start:
                    continue
                duration = (end - start).total_seconds()
                if duration <= 180 and "charge" in (current.item_type, following.item_type):
                    continue
                pause_id = build_pause_id(current.item_id, following.item_id)
                override = journey.pause_overrides.get(pause_id, {})
                location = (
                    item_location(current, "end") or item_location(following, "start")
                )
                if summary is not None:
                    summary["stages"].append({
                        "type": "pause", "time": start.isoformat(),
                        "location": override.get("location") or location,
                        "title": override.get("title"), "duration_seconds": duration,
                    })
                add_row(
                    "pause", current.end_time,
                    journey_id=journey.journey_id,
                    pause_id=pause_id,
                    duration_seconds=duration,
                    detected_location=location,
                    details=override,
                )

    connection.send_result(msg["id"], {
        "vehicles": vehicles,
        "vehicle_picture_entity": _vehicle_picture_entity(
            hass, hass.data[DOMAIN].get(entry_id, {}).get("config")
        ) if entry_id else None,
        "entry_id": entry_id,
        "date": selected_date.isoformat(),
        "journeys": journeys,
        "ocr_enabled": _ocr_enabled(hass, entry_id),
        "rows": [row for _, row in sorted(rows, key=lambda item: item[0])],
    })


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/logbook/route",
    vol.Required("entry_id"): str,
    vol.Exclusive("trip_id", "route_target"): vol.All(str, vol.Length(min=1)),
    vol.Exclusive("journey_id", "route_target"): vol.All(str, vol.Length(min=1)),
})
@websocket_api.async_response
async def async_logbook_route(hass, connection, msg):
    """Return stored route segments for a trip or journey on this vehicle."""
    entry_id = msg["entry_id"]
    if entry_id not in _vehicles(hass):
        connection.send_error(msg["id"], "not_found", "Vehicle is unavailable")
        return
    runtime = hass.data[DOMAIN][entry_id]
    if "journey_id" in msg:
        journey = await runtime["journey_storage"].load_journey_by_id(msg["journey_id"])
        if journey is None:
            connection.send_error(msg["id"], "not_found", "Journey is unavailable")
            return
        trip_ids = journey.trip_ids
    elif "trip_id" in msg:
        trip_ids = [msg["trip_id"]]
    else:
        connection.send_error(msg["id"], "invalid_format", "Select a trip or journey")
        return
    database = getattr(
        getattr(runtime.get("coordinator"), "storage", None), "database", None
    )
    anchors = (
        await database.load_elevation_anchors(list(trip_ids))
        if database is not None and hasattr(database, "load_elevation_anchors")
        else None
    )
    route = await async_build_route_feature_collection(
        runtime["route_storage"], trip_ids, elevation_anchors=anchors
    )
    connection.send_result(msg["id"], route)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/logbook/attach_receipt",
    vol.Required("entry_id"): str,
    vol.Required("charge_id"): str,
    vol.Required("file_id"): str,
})
@websocket_api.async_response
async def async_attach_receipt(hass, connection, msg):
    """Attach an uploaded receipt to an archived charging session."""
    entry_id = msg["entry_id"]
    charge_id = msg["charge_id"]
    if entry_id not in _vehicles(hass):
        connection.send_error(msg["id"], "not_found", "Vehicle is unavailable")
        return
    runtime = hass.data[DOMAIN][entry_id]
    try:
        with process_uploaded_file(hass, msg["file_id"]) as uploaded_path:
            if await runtime["charge_manager"].async_get_charge(charge_id) is None:
                connection.send_error(msg["id"], "not_found", "Charging session is unavailable")
                return
            receipt = await runtime["receipt_storage"].async_import(
                uploaded_path, target_type="charge", target_id=charge_id,
                original_name=uploaded_path.name,
            )
    except (HomeAssistantError, OSError, ValueError) as error:
        connection.send_error(msg["id"], "receipt_import_failed", str(error))
        return
    connection.send_result(msg["id"], {
        "receipt_id": receipt["receipt_id"], "ocr_enabled": _ocr_enabled(hass, entry_id),
    })


async def _receipt_and_charge(hass, connection, msg):
    """Return runtime, receipt and its charge, or None after an error."""
    if msg["entry_id"] not in _vehicles(hass):
        connection.send_error(msg["id"], "not_found", "Vehicle is unavailable")
        return None
    runtime = hass.data[DOMAIN][msg["entry_id"]]
    receipt = await runtime["receipt_storage"].async_get(msg["receipt_id"])
    if receipt is None or receipt.get("target_type") != "charge":
        connection.send_error(msg["id"], "not_found", "Receipt is unavailable")
        return None
    charge = await runtime["charge_manager"].async_get_charge(receipt["target_id"])
    if charge is None:
        connection.send_error(msg["id"], "not_found", "Charging session is unavailable")
        return None
    return runtime, receipt, charge


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/logbook/analyze_receipt",
    vol.Required("entry_id"): str,
    vol.Required("receipt_id"): vol.All(str, vol.Length(min=1)),
})
@websocket_api.async_response
async def async_analyze_receipt(hass, connection, msg):
    """Read a stored receipt with OCR and return the values to review."""
    found = await _receipt_and_charge(hass, connection, msg)
    if found is None:
        return
    runtime, _, charge = found
    try:
        receipt = await runtime["receipt_storage"].async_analyze(
            msg["receipt_id"],
            ocr_client(hass, hass.config_entries.async_get_entry(msg["entry_id"])),
        )
    except (FordTriplogOCRError, HomeAssistantError, OSError, RuntimeError, ValueError) as error:
        _LOGGER.warning(
            "Receipt OCR from the panel failed: receipt_id=%s error=%s",
            msg["receipt_id"], error,
        )
        connection.send_error(msg["id"], "ocr_failed", str(error))
        return
    connection.send_result(
        msg["id"], receipt_proposal(runtime["charge_manager"], charge, receipt)
    )


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/logbook/apply_receipt",
    vol.Required("entry_id"): str,
    vol.Required("receipt_id"): vol.All(str, vol.Length(min=1)),
    vol.Required("energy_kwh"): vol.Any(None, vol.Coerce(float)),
    vol.Required("cost_total"): vol.Any(None, vol.Coerce(float)),
    vol.Required("currency"): vol.Match(r"[A-Z]{3}$"),
})
@websocket_api.async_response
async def async_apply_receipt(hass, connection, msg):
    """Apply reviewed receipt values to the charge of the receipt."""
    for value in (msg["energy_kwh"], msg["cost_total"]):
        if value is not None and (not isfinite(value) or value < 0):
            connection.send_error(msg["id"], "invalid_format", "Check energy and total")
            return
    found = await _receipt_and_charge(hass, connection, msg)
    if found is None:
        return
    runtime, receipt, charge = found
    try:
        result = await async_apply_receipt_values(
            runtime["charge_manager"], runtime["receipt_storage"], receipt, charge,
            energy=msg["energy_kwh"], total=msg["cost_total"], currency=msg["currency"],
        )
    except (HomeAssistantError, OSError, RuntimeError, ValueError) as error:
        connection.send_error(msg["id"], "archive_failed", str(error))
        return
    if not result.updated:
        connection.send_error(msg["id"], "archive_failed", "Charging session could not be saved")
        return
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/logbook/edit_charge",
    vol.Required("entry_id"): str,
    vol.Required("charge_id"): vol.All(str, vol.Length(min=1)),
    vol.Required("cost_total"): vol.Any(None, vol.Coerce(float)),
    vol.Optional("currency"): vol.Any(None, vol.Match(r"[A-Z]{3}$")),
})
@websocket_api.async_response
async def async_edit_charge(hass, connection, msg):
    """Edit an archived charge without dropping its receipt or energy data."""
    entry_id = msg["entry_id"]
    if entry_id not in _vehicles(hass):
        connection.send_error(msg["id"], "not_found", "Vehicle is unavailable")
        return
    manager = hass.data[DOMAIN][entry_id]["charge_manager"]
    charge = await manager.async_get_charge(msg["charge_id"])
    if charge is None:
        connection.send_error(msg["id"], "not_found", "Charging session is unavailable")
        return

    cost = msg["cost_total"]
    currency = msg.get("currency")
    if cost is not None and (not isfinite(cost) or cost < 0 or not currency):
        connection.send_error(msg["id"], "invalid_format", "Check the total and currency")
        return
    charge.begin_manual_cost_edit()
    # A manual total supersedes the component breakdown.
    charge.energy_cost = charge.session_fee = charge.time_fee = None
    charge.blocking_fee = charge.parking_fee = charge.other_cost = None
    charge.cost_total = cost
    charge.currency = currency if cost is not None else None
    charge.cost_source = "manual" if cost is not None else "none"
    charge.cost_verified = cost is not None
    charge.finalize_costs()

    result = await manager.async_update_charge(charge)
    if not result.updated:
        connection.send_error(msg["id"], "archive_failed", "Charging session could not be saved")
        return
    connection.send_result(msg["id"])


def _script_version(script: Path) -> str:
    """Cache key for the panel script: build plus a content hash.

    Test and beta builds often keep the same BUILD while logbook.js changes;
    the hash makes the browser load the new script without Ctrl+F5.
    """
    try:
        digest = hashlib.sha256(script.read_bytes()).hexdigest()[:10]
    except OSError:
        return str(BUILD)
    return f"{BUILD}-{digest}"


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/logbook/charge_power",
    vol.Required("entry_id"): str,
    vol.Required("charge_id"): vol.All(str, vol.Length(min=1)),
})
@websocket_api.async_response
async def async_charge_power(hass, connection, msg):
    """Return the recorded charging power curve of one charge."""
    entry_id = msg["entry_id"]
    if entry_id not in _vehicles(hass):
        connection.send_error(msg["id"], "not_found", "Vehicle is unavailable")
        return
    runtime = hass.data[DOMAIN][entry_id]
    coordinator = runtime.get("coordinator")
    curve = _live_power_curve(coordinator)
    if not curve or curve.get("charge_id") != msg["charge_id"]:
        curve = await coordinator.storage.database.load_charge_power_curve(
            msg["charge_id"]
        )
    if not curve:
        connection.send_error(msg["id"], "not_found", "No charging curve")
        return
    connection.send_result(msg["id"], {
        "charge_id": msg["charge_id"],
        "status": curve.get("status"),
        "unit": curve.get("unit") or "kW",
        "samples": curve.get("samples") or [],
        **summarize_charge_power(curve.get("samples") or []),
    })


def _period_prefix(period: str, key: str | None) -> tuple[str | None, str | None]:
    """Validated date prefix of a statistics period and of the one before."""
    today = dt_util.now().date()
    if period == "all":
        return None, None
    if period == "year":
        year = int(key) if key else today.year
        if not 1990 <= year <= 2200:
            raise ValueError(key)
        return f"{year:04d}", f"{year - 1:04d}"
    year, month = (int(part) for part in key.split("-")) if key else (today.year, today.month)
    if not (1990 <= year <= 2200 and 1 <= month <= 12):
        raise ValueError(key)
    previous = (year - 1, 12) if month == 1 else (year, month - 1)
    return f"{year:04d}-{month:02d}", f"{previous[0]:04d}-{previous[1]:02d}"


def _vehicle_overview(info: dict | None) -> dict | None:
    """Vehicle master data with computed end dates for the statistics tab."""
    from calendar import monthrange

    from .vehicle_warranty import _parse_date, warranty_end_date

    if not info:
        return None
    today = dt_util.now().date()
    first = _parse_date(info.get("first_registration"))
    info["first_registration"] = first.isoformat() if first else info.get("first_registration")
    odometer = info.get("odometer_km")

    financing = info.get("financing")
    if financing:
        start = _parse_date(financing.get("start_date"))
        end = _parse_date(financing.get("end_date"))
        months = financing.get("duration_months") or 0
        if end is None and start and months:
            years, month = divmod(start.month - 1 + int(months), 12)
            target_year = start.year + years
            day = min(start.day, monthrange(target_year, month + 1)[1])
            end = date(target_year, month + 1, day) - timedelta(days=1)
        financing["end_date"] = end.isoformat() if end else None
        financing["days_left"] = (end - today).days if end else None
        annual = financing.get("annual_mileage")
        if annual and start and months:
            financing["allowed_km"] = round(annual * int(months) / 12)
            elapsed = max(0, (min(today, end or today) - start).days)
            financing["allowed_km_today"] = round(annual * elapsed / 365.25)
            # Without the odometer at contract start, the reading counts as the
            # contract mileage only for new vehicles (start near registration).
            if odometer is not None and first and abs((start - first).days) <= 90:
                financing["driven_km"] = odometer
                # Linear projection to the contract end at the pace so far.
                total = (end - start).days if end else 0
                if elapsed >= 30 and total > elapsed:
                    projected = round(odometer * total / elapsed)
                    financing["projected_km"] = projected
                    financing["projected_excess_km"] = projected - financing["allowed_km"]
                    rate = financing.get("excess_km_rate")
                    if rate and projected > financing["allowed_km"]:
                        financing["projected_excess_cost"] = round(
                            (projected - financing["allowed_km"]) * rate, 2
                        )

    warranties = []
    labels = {"vehicle": 0, "ev_components": 1, "hv_battery": 2}
    for warranty in sorted(info.get("warranties") or [], key=lambda w: labels.get(w["warranty_type"], 9)):
        end = warranty_end_date(info["first_registration"], warranty.get("duration_years"))
        warranties.append({
            "type": warranty["warranty_type"],
            "end_date": end,
            "days_left": (date.fromisoformat(end) - today).days if end else None,
            "mileage_limit_km": warranty.get("mileage_limit_km"),
            "km_left": (
                warranty["mileage_limit_km"] - odometer
                if warranty.get("mileage_limit_km") and odometer is not None else None
            ),
        })
    info["warranties"] = warranties

    insurance = info.get("insurance")
    if insurance:
        end = _parse_date(insurance.get("valid_to"))
        insurance["valid_to"] = end.isoformat() if end else insurance.get("valid_to")
        insurance["days_left"] = (end - today).days if end else None
    return info


def _running_period_until(
    period: str, prefix: str | None, previous: str | None,
) -> str | None:
    """Exclusive end in the previous period matching today, or None.

    In the running month, December 1–19 is compared with November 1–19
    (until ``"2026-11-20"``); in the running year, with the year before
    up to the same date. Finished periods are compared in full.
    """
    if not prefix or not previous:
        return None
    today = dt_util.now().date()
    if period == "month" and prefix == today.strftime("%Y-%m"):
        return f"{previous}-{today.day + 1:02d}"
    if period == "year" and prefix == str(today.year):
        try:
            same_day = today.replace(year=today.year - 1)
        except ValueError:  # 29 February
            same_day = today.replace(year=today.year - 1, day=28)
        return (same_day + timedelta(days=1)).isoformat()
    return None


def _place_label(hass: HomeAssistant, trip: dict, endpoint: str) -> str:
    """Zone name, else town, else the last part of the address."""
    zone = _zone_name(
        hass, trip.get(f"{endpoint}_latitude"), trip.get(f"{endpoint}_longitude")
    )
    if zone:
        return zone
    if trip.get(f"{endpoint}_city"):
        return str(trip[f"{endpoint}_city"])
    address = trip.get(f"{endpoint}_address")
    if not address:
        return "?"
    parts = [part.strip() for part in str(address).split(",") if part.strip()]
    return parts[-1] if parts else "?"


def _driving_statistics(hass: HomeAssistant, data: dict) -> dict:
    """Top trips, frequent routes and destinations of a period."""
    trips = data.pop("trips")
    for trip in trips:
        trip["from"] = _place_label(hass, trip, "start")
        trip["to"] = _place_label(hass, trip, "end")
    driven = [trip for trip in trips if (trip.get("distance_km") or 0) > 0]

    def summary(trip):
        distance = trip["distance_km"]
        energy = trip.get("energy_kwh")
        return {
            "trip_id": trip["trip_id"],
            "start_time": trip["start_time"],
            "from": trip["from"],
            "to": trip["to"],
            "distance_km": round(distance, 1),
            "duration_seconds": trip.get("duration_seconds"),
            "consumption_kwh_100km": (
                round(energy * 100 / distance, 1) if energy is not None else None
            ),
        }

    routes: dict[tuple[str, str], dict] = {}
    destinations: dict[str, dict] = {}
    for trip in driven:
        route = routes.setdefault((trip["from"], trip["to"]), {
            "from": trip["from"], "to": trip["to"], "count": 0,
            "distance_km": 0.0, "energy_kwh": 0.0,
        })
        route["count"] += 1
        route["distance_km"] += trip["distance_km"]
        route["energy_kwh"] += trip.get("energy_kwh") or 0.0
        destination = destinations.setdefault(trip["to"], {"name": trip["to"], "count": 0})
        destination["count"] += 1
    for route in routes.values():
        route["consumption_kwh_100km"] = (
            round(route["energy_kwh"] * 100 / route["distance_km"], 1)
            if route["distance_km"] else None
        )
        route["distance_km"] = round(route["distance_km"], 1)
        route.pop("energy_kwh")

    data["top_trips"] = [
        summary(trip) for trip in sorted(
            driven, key=lambda trip: trip["distance_km"], reverse=True
        )[:5]
    ]
    data["top_routes"] = sorted(
        routes.values(), key=lambda route: (route["count"], route["distance_km"]),
        reverse=True,
    )[:8]
    data["top_destinations"] = sorted(
        destinations.values(), key=lambda item: item["count"], reverse=True
    )[:8]
    return data


@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/statistics",
    vol.Optional("entry_id"): str,
    vol.Optional("period", default="month"): vol.In(["month", "year", "all"]),
    vol.Optional("key"): str,
})
@websocket_api.async_response
async def async_statistics(hass, connection, msg):
    """Driving statistics of one vehicle for a month, a year or overall."""
    vehicles = _vehicles(hass)
    entry_id = msg.get("entry_id")
    if entry_id is not None and entry_id not in vehicles:
        connection.send_error(msg["id"], "not_found", "Vehicle is unavailable")
        return
    entry_id = entry_id or next(iter(vehicles), None)
    period = msg.get("period", "month")
    try:
        if period not in ("month", "year", "all"):
            raise ValueError(period)
        prefix, previous = _period_prefix(period, msg.get("key"))
    except (TypeError, ValueError):
        connection.send_error(msg["id"], "invalid_format", "Invalid period")
        return
    result = {
        "vehicles": vehicles, "entry_id": entry_id, "period": period, "key": prefix,
    }
    database = None
    if entry_id:
        coordinator = hass.data[DOMAIN][entry_id].get("coordinator")
        database = getattr(getattr(coordinator, "storage", None), "database", None)
    if database is None or not hasattr(database, "load_trip_statistics"):
        connection.send_result(msg["id"], result)
        return
    data = await database.load_trip_statistics(period, prefix)
    data["vehicle"] = _vehicle_overview(data.get("vehicle"))
    result.update(_driving_statistics(hass, data))
    result["previous_key"] = previous
    # A running month or year is compared with the same days before.
    until = _running_period_until(period, prefix, previous)
    result["previous_until"] = until
    result["previous_totals"] = (
        await database.load_trip_totals(previous, until) if previous else None
    )
    result["currency"] = str(hass.config.currency or "CHF").upper()
    connection.send_result(msg["id"], result)


def _charge_place_label(hass: HomeAssistant, charge: dict) -> str:
    """Zone name, else charging site, else town, else the last address part."""
    zone = _zone_name(hass, charge.get("latitude"), charge.get("longitude"))
    if zone:
        return zone
    for key in ("site_name", "city"):
        if charge.get(key):
            return str(charge[key])
    parts = [part.strip() for part in str(charge.get("address") or "").split(",") if part.strip()]
    return parts[-1] if parts else "?"


def _charging_lists(hass: HomeAssistant, data: dict) -> dict:
    """Places, providers, largest and fastest charges of a period."""

    charges = data.pop("charges")
    place_names = {"home": "@home", "work": "@work"}
    for charge in charges:
        charge["place_label"] = _charge_place_label(hass, charge)
        duration = charging_duration_seconds(charge)
        charge["duration_seconds"] = duration
        energy = charge.get("energy_kwh")
        charge["average_kw"] = charge.get("power_average_kw") or (
            round(energy * 3600 / duration, 1) if energy and duration and duration >= 300 else None
        )

    def summary(charge):
        return {
            "charge_id": charge["charge_id"],
            "start_time": charge["start_time"],
            "place": charge["place_label"],
            "provider": charge.get("provider"),
            "is_dc": bool(charge.get("is_dc")),
            "energy_kwh": charge.get("energy_kwh"),
            "start_soc": charge.get("start_soc"),
            "end_soc": charge.get("end_soc"),
            "duration_seconds": charge.get("duration_seconds"),
            "average_kw": charge.get("average_kw"),
            "peak_kw": charge.get("power_peak_kw"),
            "cost": charge.get("cost_total"),
            "currency": charge.get("currency"),
        }

    def group(key_function):
        groups: dict[str, dict] = {}
        for charge in charges:
            key = key_function(charge)
            item = groups.setdefault(key, {
                "name": key, "count": 0, "energy_kwh": 0.0, "cost": None,
                "_priced_kwh": 0.0, "_power": [], "peak_kw": None,
                "currency": charge.get("currency"),
            })
            item["count"] += 1
            item["energy_kwh"] += charge.get("energy_kwh") or 0.0
            if charge.get("cost_total") is not None:
                item["cost"] = (item["cost"] or 0.0) + charge["cost_total"]
                item["_priced_kwh"] += charge.get("billed_kwh") or charge.get("energy_kwh") or 0.0
            if charge.get("average_kw"):
                item["_power"].append(charge["average_kw"])
            if charge.get("power_peak_kw") is not None:
                item["peak_kw"] = max(item["peak_kw"] or 0, charge["power_peak_kw"])
        result = []
        for item in groups.values():
            priced = item.pop("_priced_kwh")
            power = item.pop("_power")
            item["energy_kwh"] = round(item["energy_kwh"], 1)
            item["price_per_kwh"] = (
                round(item["cost"] / priced, 4) if item["cost"] is not None and priced else None
            )
            item["cost"] = round(item["cost"], 2) if item["cost"] is not None else None
            item["average_kw"] = round(sum(power) / len(power), 1) if power else None
            result.append(item)
        return sorted(result, key=lambda item: (item["count"], item["energy_kwh"]), reverse=True)[:8]

    data["top_places"] = group(lambda charge: charge["place_label"])
    # Own tariffs are «home» / «work» whatever site or operator is stored;
    # without an operator the charging site name stands for the provider.
    # Charges in the home zone without the home tariff (e.g. before the
    # tariff was set up) are home charges too; without operator or site
    # name the place stands for the provider.
    data["top_providers"] = group(
        lambda charge: place_names.get(charge.get("place"))
        or ("@home" if _in_home_zone(hass, charge.get("latitude"), charge.get("longitude")) else None)
        or charge.get("provider") or charge.get("site_name") or charge["place_label"]
    )
    data["largest_charges"] = [
        summary(charge) for charge in sorted(
            charges, key=lambda charge: charge.get("energy_kwh") or 0, reverse=True
        )[:5]
    ]
    fast = [
        charge for charge in charges
        if charge.get("average_kw") and (charge.get("energy_kwh") or 0) >= 2
    ]
    data["fastest_charges"] = [
        summary(charge) for charge in sorted(
            fast, key=lambda charge: charge["average_kw"], reverse=True
        )[:5]
    ]
    return data


def _statistics_database(hass: HomeAssistant, connection, msg):
    """Resolve the vehicle and its database for a statistics request."""
    vehicles = _vehicles(hass)
    entry_id = msg.get("entry_id")
    if entry_id is not None and entry_id not in vehicles:
        connection.send_error(msg["id"], "not_found", "Vehicle is unavailable")
        return None
    entry_id = entry_id or next(iter(vehicles), None)
    period = msg.get("period", "month")
    try:
        if period not in ("month", "year", "all"):
            raise ValueError(period)
        prefix, previous = _period_prefix(period, msg.get("key"))
    except (TypeError, ValueError):
        connection.send_error(msg["id"], "invalid_format", "Invalid period")
        return None
    database = None
    if entry_id:
        coordinator = hass.data[DOMAIN][entry_id].get("coordinator")
        database = getattr(getattr(coordinator, "storage", None), "database", None)
    result = {
        "vehicles": vehicles, "entry_id": entry_id, "period": period, "key": prefix,
        "previous_key": previous,
        "previous_until": _running_period_until(period, prefix, previous),
        "currency": str(hass.config.currency or "CHF").upper(),
    }
    return result, database


@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/charging_statistics",
    vol.Optional("entry_id"): str,
    vol.Optional("period", default="month"): vol.In(["month", "year", "all"]),
    vol.Optional("key"): str,
})
@websocket_api.async_response
async def async_charging_statistics(hass, connection, msg):
    """Charging statistics of one vehicle for a month, a year or overall."""
    resolved = _statistics_database(hass, connection, msg)
    if resolved is None:
        return
    result, database = resolved
    if database is None or not hasattr(database, "load_charge_statistics"):
        connection.send_result(msg["id"], result)
        return
    data = await database.load_charge_statistics(
        result["period"], result["key"], result["previous_key"], result["previous_until"]
    )
    result.update(_charging_lists(hass, data))
    connection.send_result(msg["id"], result)


_REPAIR_ACTIONS = (
    "update_trip", "copy_endpoint", "delete_trip",
    "update_charge", "delete_charge", "merge_charges", "undo", "get_trip", "get_charge", "rebuild_route",
)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/repair",
    vol.Required("entry_id"): str,
    vol.Required("action"): vol.In(_REPAIR_ACTIONS),
    vol.Optional("trip_id"): vol.All(str, vol.Length(min=1)),
    vol.Optional("charge_id"): vol.All(str, vol.Length(min=1)),
    vol.Optional("other_id"): vol.All(str, vol.Length(min=1)),
    vol.Optional("endpoint"): vol.In(["start", "end"]),
    vol.Optional("source"): vol.In(["previous", "next"]),
    vol.Optional("changes"): dict,
    vol.Optional("log_id"): vol.Coerce(int),
    vol.Optional("entity_id"): vol.Match(r"^device_tracker\.[a-z0-9_]+$"),
})
@websocket_api.async_response
async def async_repair(hass, connection, msg):
    """Repair a stored trip or charge; every change can be undone."""
    entry_id = msg["entry_id"]
    if entry_id not in _vehicles(hass):
        connection.send_error(msg["id"], "not_found", "Vehicle is unavailable")
        return
    repairs = TripRepairs(hass, hass.data[DOMAIN][entry_id])
    action = msg["action"]
    try:
        if action == "update_trip":
            result = await repairs.async_update_trip(msg["trip_id"], msg.get("changes") or {})
        elif action == "copy_endpoint":
            result = await repairs.async_copy_endpoint(
                msg["trip_id"], msg.get("endpoint", "start"), msg.get("source", "previous")
            )
        elif action == "delete_trip":
            result = await repairs.async_delete_trip(msg["trip_id"])
        elif action == "update_charge":
            result = await repairs.async_update_charge(msg["charge_id"], msg.get("changes") or {})
        elif action == "delete_charge":
            result = await repairs.async_delete_charge(msg["charge_id"])
        elif action == "merge_charges":
            result = await repairs.async_merge_charges(msg["charge_id"], msg["other_id"])
        elif action == "get_trip":
            result = await repairs.async_get("trip", msg["trip_id"])
            result["route_sources"] = repairs.route_sources()
        elif action == "rebuild_route":
            result = await repairs.async_rebuild_route(msg["trip_id"], msg.get("entity_id"))
        elif action == "get_charge":
            result = await repairs.async_get("charge", msg["charge_id"])
        else:
            result = await repairs.async_undo(msg["log_id"])
    except KeyError as error:
        connection.send_error(msg["id"], "invalid_format", f"Missing {error.args[0]}")
        return
    except RepairError as error:
        connection.send_error(msg["id"], error.code, str(error))
        return
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): "ford_triplog/repair_log",
    vol.Required("entry_id"): str,
    vol.Optional("limit", default=50): vol.All(vol.Coerce(int), vol.Range(min=1, max=500)),
})
@websocket_api.async_response
async def async_repair_log(hass, connection, msg):
    """List the latest repairs of one vehicle, newest first."""
    entry_id = msg["entry_id"]
    if entry_id not in _vehicles(hass):
        connection.send_error(msg["id"], "not_found", "Vehicle is unavailable")
        return
    repairs = TripRepairs(hass, hass.data[DOMAIN][entry_id])
    connection.send_result(msg["id"], {"entries": await repairs.async_log(msg.get("limit", 50))})


async def async_register_logbook(hass: HomeAssistant) -> None:
    """Register the shared sidebar once for all configured vehicles."""
    domain_data = hass.data[DOMAIN]
    if "_logbook_registration_lock" not in domain_data:
        domain_data["_logbook_registration_lock"] = Lock()
    async with domain_data["_logbook_registration_lock"]:
        if not domain_data.get(_API_REGISTERED):
            script = Path(__file__).parent / "frontend" / "logbook.js"
            await hass.http.async_register_static_paths([
                StaticPathConfig(_SCRIPT_PATH, str(script), cache_headers=False),
            ])
            websocket_api.async_register_command(hass, async_logbook)
            websocket_api.async_register_command(hass, async_logbook_route)
            websocket_api.async_register_command(hass, async_attach_receipt)
            websocket_api.async_register_command(hass, async_analyze_receipt)
            websocket_api.async_register_command(hass, async_apply_receipt)
            websocket_api.async_register_command(hass, async_edit_charge)
            websocket_api.async_register_command(hass, async_charge_power)
            websocket_api.async_register_command(hass, async_statistics)
            websocket_api.async_register_command(hass, async_charging_statistics)
            websocket_api.async_register_command(hass, async_repair)
            websocket_api.async_register_command(hass, async_repair_log)
            domain_data[_API_REGISTERED] = True
        if not domain_data.get("_logbook_panel_registered"):
            script_version = await hass.async_add_executor_job(
                _script_version, Path(__file__).parent / "frontend" / "logbook.js"
            )
            await panel_custom.async_register_panel(
                hass,
                webcomponent_name="ford-triplog-logbook",
                frontend_url_path=_PANEL_PATH,
                sidebar_title="Triplog",
                sidebar_icon="mdi:book-open-page-variant",
                module_url=f"{_SCRIPT_PATH}?v={script_version}",
                require_admin=True,
                trust_external=True,
            )
            domain_data["_logbook_panel_registered"] = True


def async_remove_logbook_if_unused(hass: HomeAssistant) -> None:
    """Remove the sidebar when the final vehicle is unloaded."""
    domain_data = hass.data[DOMAIN]
    if not _vehicles(hass) and domain_data.pop("_logbook_panel_registered", False):
        frontend.async_remove_panel(hass, _PANEL_PATH)
