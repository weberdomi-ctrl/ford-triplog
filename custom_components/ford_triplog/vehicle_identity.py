"""Vehicle identity helpers for Ford Triplog."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_CHARGING,
    CONF_IGNITION,
    CONF_LAST_CHARGE,
    CONF_ODOMETER,
    CONF_SOC,
    CONF_TRACKER,
)

# VINs are 17 characters and do not use I, O or Q.
_VIN_RE = re.compile(r"(?<![A-Z0-9])([A-HJ-NPR-Z0-9]{17})(?![A-Z0-9])", re.IGNORECASE)
_VIN_LABEL_RE = re.compile(r"\bVIN\s*[:=\-]?\s*([A-HJ-NPR-Z0-9]{17})\b", re.IGNORECASE)

_SOURCE_ENTITY_KEYS = (
    CONF_IGNITION,
    CONF_ODOMETER,
    CONF_SOC,
    CONF_CHARGING,
    CONF_LAST_CHARGE,
    CONF_TRACKER,
)


@dataclass(slots=True, frozen=True)
class FordTriplogVehicleIdentity:
    """Vehicle identity discovered from Home Assistant registries."""

    vin: str | None = None
    name: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    source: str | None = None
    device_id: str | None = None
    entity_id: str | None = None

    @property
    def unique_key(self) -> str | None:
        """Return a stable config-entry unique key when available."""
        if self.vin:
            return f"vehicle:{self.vin.lower()}"
        if self.device_id:
            return f"device:{self.device_id}"
        return None


_SUPPORTED_PLUG_STATUS_SOURCES = {"fordconnect_query", "fordpass"}
_SUPPORTED_CHARGE_LOG_SOURCES = {"fordpass"}
_SUPPORTED_CHARGE_POWER_SOURCES = {"fordpass", "jac_ha_connector"}
# Names of the calculated charging power (kW) of the JAC connector. Its raw
# value ``charge_power_raw`` has no unit, stays 0 and must not match.
_JAC_CHARGE_POWER_TOKENS = ("ladeleistung", "chargingpower", "chargepower")


def _registry_token(value: Any) -> str:
    """Return a registry value normalized for capability matching."""
    return "".join(char for char in str(value or "").lower() if char.isalnum())


def _plug_status_candidate_score(entity_entry: Any) -> int:
    """Return how likely one registry entity is the Ford EV plug sensor."""
    values = {
        "entity_id": _registry_token(getattr(entity_entry, "entity_id", None)),
        "unique_id": _registry_token(getattr(entity_entry, "unique_id", None)),
        "translation_key": _registry_token(
            getattr(entity_entry, "translation_key", None)
        ),
        "original_name": _registry_token(
            getattr(entity_entry, "original_name", None)
        ),
        "name": _registry_token(getattr(entity_entry, "name", None)),
    }

    score = 0
    for key, value in values.items():
        if not value:
            continue
        if value == "elvehplug" or value.endswith("elvehplug"):
            score = max(score, 120 if key == "translation_key" else 110)
        elif "xevplugchargerstatus" in value:
            score = max(score, 105)
        elif value in {"evplugstatus", "evsteckerstatus"}:
            score = max(score, 90)
        elif "plugstatus" in value and ("ev" in value or "veh" in value):
            score = max(score, 70)

    return score


def _charge_log_candidate_score(entity_entry: Any) -> int:
    """Return how likely one registry entity is the FordPass charge log.

    FordPass exposes the energy transfer log ("Lade Log" / charge log) as a
    sensor whose key is ``etl``.
    """
    values = {
        "entity_id": _registry_token(getattr(entity_entry, "entity_id", None)),
        "unique_id": _registry_token(getattr(entity_entry, "unique_id", None)),
        "translation_key": _registry_token(
            getattr(entity_entry, "translation_key", None)
        ),
        "original_name": _registry_token(
            getattr(entity_entry, "original_name", None)
        ),
    }

    score = 0
    if values["translation_key"] == "etl":
        score = max(score, 120)
    for key in ("unique_id", "entity_id"):
        value = values[key]
        if value.endswith("etl") and not value.endswith("detl"):
            score = max(score, 110 if key == "unique_id" else 100)
    if values["original_name"] in {"ladelog", "chargelog", "energytransferlog"}:
        score = max(score, 90)
    return score


def _jac_charge_power_score(entity_entry: Any) -> int:
    """Return how likely one JAC connector entity is the charging power."""
    if getattr(entity_entry, "unit_of_measurement", None) not in ("kW", "W"):
        return 0
    for key, score in (
        ("translation_key", 120),
        ("unique_id", 110),
        ("entity_id", 100),
        ("original_name", 90),
    ):
        value = _registry_token(getattr(entity_entry, key, None))
        if value.endswith(_JAC_CHARGE_POWER_TOKENS):
            return score
    return 0


def _charge_power_candidate_score(entity_entry: Any) -> int:
    """Return how likely one registry entity is the charging power.

    FordPass exposes the current charging power in kW as
    ``elvehchargingpower``. The JAC connector calculates it from the charging
    voltage and current.
    """
    if str(getattr(entity_entry, "platform", "") or "").lower() == (
        "jac_ha_connector"
    ):
        return _jac_charge_power_score(entity_entry)
    translation_key = _registry_token(
        getattr(entity_entry, "translation_key", None)
    )
    if translation_key == "elvehchargingpower":
        return 120
    for key, score in (("unique_id", 110), ("entity_id", 100)):
        value = _registry_token(getattr(entity_entry, key, None))
        if value.endswith("elvehchargingpower"):
            return score
    return 0


def _async_detect_vehicle_device_sensor(
    hass: HomeAssistant,
    config: dict[str, Any],
    identity: FordTriplogVehicleIdentity | None,
    sources: set[str],
    scorer: Any,
) -> str | None:
    """Return the best-scoring sensor on the vehicle's own device."""
    resolved_identity = identity or async_detect_vehicle_identity(hass, config)
    source = str(resolved_identity.source or "").strip().lower()
    if source not in sources:
        return None

    entity_registry = er.async_get(hass)

    device_id = resolved_identity.device_id
    if not device_id:
        charging_entity_id = config.get(CONF_CHARGING)
        charging_entry = (
            entity_registry.async_get(str(charging_entity_id))
            if charging_entity_id
            else None
        )
        device_id = getattr(charging_entry, "device_id", None)

    if not device_id:
        return None

    candidates: list[tuple[int, str]] = []
    for entity_entry in er.async_entries_for_device(
        entity_registry,
        device_id=device_id,
        include_disabled_entities=False,
    ):
        if str(getattr(entity_entry, "platform", "") or "").lower() != source:
            continue
        if not str(getattr(entity_entry, "entity_id", "")).startswith("sensor."):
            continue
        score = scorer(entity_entry)
        if score > 0:
            candidates.append((score, str(entity_entry.entity_id)))

    if not candidates:
        return None

    candidates.sort(key=lambda item: (-item[0], item[1]))
    return candidates[0][1]


def async_detect_vehicle_plug_entity(
    hass: HomeAssistant,
    config: dict[str, Any],
    identity: FordTriplogVehicleIdentity | None = None,
) -> str | None:
    """Auto-detect the optional Ford EV plug-status entity.

    The capability is deliberately limited to Ford Connect/FordPass and is
    discovered on the same Home Assistant device as the configured vehicle
    entities. Other vehicle adapters, such as JAC, keep the existing charging
    lifecycle and do not need an additional configuration field.
    """
    return _async_detect_vehicle_device_sensor(
        hass,
        config,
        identity,
        _SUPPORTED_PLUG_STATUS_SOURCES,
        _plug_status_candidate_score,
    )


def async_detect_vehicle_charge_log_entity(
    hass: HomeAssistant,
    config: dict[str, Any],
    identity: FordTriplogVehicleIdentity | None = None,
) -> str | None:
    """Auto-detect the optional FordPass charge log (energy transfer log).

    The sensor lists the last FordPass charging sessions with a stable ID per
    session. Only FordPass provides it; it lives on the vehicle's device.
    """
    return _async_detect_vehicle_device_sensor(
        hass,
        config,
        identity,
        _SUPPORTED_CHARGE_LOG_SOURCES,
        _charge_log_candidate_score,
    )


def async_detect_vehicle_charge_power_entity(
    hass: HomeAssistant,
    config: dict[str, Any],
    identity: FordTriplogVehicleIdentity | None = None,
) -> str | None:
    """Auto-detect the optional charging power sensor of the vehicle (kW)."""
    return _async_detect_vehicle_device_sensor(
        hass,
        config,
        identity,
        _SUPPORTED_CHARGE_POWER_SOURCES,
        _charge_power_candidate_score,
    )


def _extract_vin(value: Any) -> str | None:
    """Extract a VIN from a registry value."""
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None

    labelled = _VIN_LABEL_RE.search(text)
    if labelled:
        return labelled.group(1).upper()

    match = _VIN_RE.search(text)
    if match:
        return match.group(1).upper()
    return None


def _clean_vehicle_name(value: Any, vin: str | None) -> str | None:
    """Return a human-readable device name without an embedded VIN."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    if vin:
        text = re.sub(
            rf"\s*[\[(]?\s*VIN\s*:\s*{re.escape(vin)}\s*[\])]?\s*",
            " ",
            text,
            flags=re.IGNORECASE,
        ).strip()
        text = re.sub(r"\s{2,}", " ", text)

    if vin and text.upper() == f"VIN: {vin}":
        return None
    if _extract_vin(text) == text.upper():
        return None
    return text or None


def async_detect_vehicle_identity(
    hass: HomeAssistant,
    config: dict[str, Any],
) -> FordTriplogVehicleIdentity:
    """Discover vehicle identity from the configured source entities."""
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)

    candidates: list[tuple[Any, Any]] = []
    for key in _SOURCE_ENTITY_KEYS:
        entity_id = config.get(key)
        if not entity_id:
            continue
        entity_entry = entity_registry.async_get(str(entity_id))
        if entity_entry is None:
            continue
        device_entry = (
            device_registry.async_get(entity_entry.device_id)
            if entity_entry.device_id
            else None
        )
        candidates.append((entity_entry, device_entry))

    if not candidates:
        return FordTriplogVehicleIdentity()

    # Prefer the first configured entity that belongs to a device. The normal
    # Ford Connect/FordPass setup points all vehicle entities at the same HA device.
    entity_entry, device_entry = next(
        ((entity, device) for entity, device in candidates if device is not None),
        candidates[0],
    )

    vin: str | None = None
    if device_entry is not None:
        for identifier in device_entry.identifiers:
            for part in identifier:
                vin = _extract_vin(part)
                if vin:
                    break
            if vin:
                break

        if not vin:
            for value in (
                getattr(device_entry, "name_by_user", None),
                getattr(device_entry, "name", None),
                getattr(device_entry, "model", None),
                getattr(device_entry, "serial_number", None),
            ):
                vin = _extract_vin(value)
                if vin:
                    break

    if not vin:
        for entity, _device in candidates:
            for value in (
                getattr(entity, "entity_id", None),
                getattr(entity, "name", None),
                getattr(entity, "original_name", None),
                getattr(entity, "unique_id", None),
            ):
                vin = _extract_vin(value)
                if vin:
                    break
            if vin:
                break

    name: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    if device_entry is not None:
        manufacturer_value = getattr(device_entry, "manufacturer", None)
        model_value = getattr(device_entry, "model", None)
        manufacturer = str(manufacturer_value).strip() if manufacturer_value else None
        model = str(model_value).strip() if model_value else None
        for value in (
            getattr(device_entry, "name_by_user", None),
            getattr(device_entry, "name", None),
            model_value,
        ):
            name = _clean_vehicle_name(value, vin)
            if name:
                break

    source_value = getattr(entity_entry, "platform", None)
    source = str(source_value).strip() if source_value else None

    return FordTriplogVehicleIdentity(
        vin=vin,
        name=name,
        manufacturer=manufacturer,
        model=model,
        source=source,
        device_id=getattr(entity_entry, "device_id", None),
        entity_id=getattr(entity_entry, "entity_id", None),
    )
