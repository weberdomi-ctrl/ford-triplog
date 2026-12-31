"""Auto-detection of FordPass plug sensor and charge log on the vehicle device."""
from __future__ import annotations

import pytest
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ford_triplog.vehicle_identity import (
    FordTriplogVehicleIdentity,
    async_detect_vehicle_charge_log_entity,
    async_detect_vehicle_charge_power_entity,
    async_detect_vehicle_plug_entity,
)


def _ford_device(hass, platform: str = "fordpass"):
    entry = MockConfigEntry(domain=platform)
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(platform, "WF0TESTVIN0000000")},
        manufacturer="Ford",
    )
    registry = er.async_get(hass)
    for key in ("elvehplug", "etl", "elvehchargingpower", "soc", "lastcharge"):
        registry.async_get_or_create(
            "sensor",
            platform,
            f"WF0TESTVIN0000000_{key}",
            suggested_object_id=f"fordpass_wf0testvin0000000_{key}",
            device_id=device.id,
            config_entry=entry,
        )
    return device


async def test_fordpass_charge_log_and_plug_are_detected(hass) -> None:
    device = _ford_device(hass)
    identity = FordTriplogVehicleIdentity(source="fordpass", device_id=device.id)

    assert (
        async_detect_vehicle_charge_log_entity(hass, {}, identity)
        == "sensor.fordpass_wf0testvin0000000_etl"
    )
    assert (
        async_detect_vehicle_plug_entity(hass, {}, identity)
        == "sensor.fordpass_wf0testvin0000000_elvehplug"
    )


async def test_charge_log_is_fordpass_only(hass) -> None:
    device = _ford_device(hass, platform="fordconnect_query")
    identity = FordTriplogVehicleIdentity(source="fordconnect_query", device_id=device.id)

    assert async_detect_vehicle_charge_log_entity(hass, {}, identity) is None
    # Ford Connect keeps its plug sensor detection.
    assert async_detect_vehicle_plug_entity(hass, {}, identity) is not None


def _jac_device(hass, sensors):
    """JAC connector device; sensors are (unique key, object id, unit)."""
    entry = MockConfigEntry(domain="jac_ha_connector")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("jac_ha_connector", "TESTVIN0000000000")},
        manufacturer="JAC",
    )
    for key, object_id, unit in sensors:
        er.async_get(hass).async_get_or_create(
            "sensor", "jac_ha_connector", f"TESTVIN0000000000_{key}",
            suggested_object_id=f"test_jac_{object_id}",
            unit_of_measurement=unit, device_id=device.id, config_entry=entry,
        )
    return FordTriplogVehicleIdentity(
        source="jac_ha_connector", device_id=device.id
    )


RAW_SENSORS = [
    ("charge_power_raw", "charge_power_raw", None),
    ("charge_voltage", "charge_voltage", "V"),
    ("ac_charge_current", "ac_charge_current", "A"),
]


async def test_fordpass_charging_power_is_detected(hass) -> None:
    device = _ford_device(hass)
    identity = FordTriplogVehicleIdentity(source="fordpass", device_id=device.id)

    assert (
        async_detect_vehicle_charge_power_entity(hass, {}, identity)
        == "sensor.fordpass_wf0testvin0000000_elvehchargingpower"
    )


@pytest.mark.parametrize(
    ("key", "object_id"),
    [("calculated_kw", "ladeleistung"), ("charging_power", "power"),
     ("charge_power", "power")],
)
async def test_jac_charging_power_is_detected(hass, key, object_id) -> None:
    identity = _jac_device(hass, [*RAW_SENSORS, (key, object_id, "kW")])

    assert (
        async_detect_vehicle_charge_power_entity(hass, {}, identity)
        == f"sensor.test_jac_{object_id}"
    )
    # The JAC keeps its charging lifecycle without plug sensor and charge log.
    assert async_detect_vehicle_plug_entity(hass, {}, identity) is None
    assert async_detect_vehicle_charge_log_entity(hass, {}, identity) is None


async def test_jac_raw_charging_power_is_not_used(hass) -> None:
    """The raw value has no unit and always reports 0."""
    identity = _jac_device(hass, RAW_SENSORS)

    assert async_detect_vehicle_charge_power_entity(hass, {}, identity) is None
