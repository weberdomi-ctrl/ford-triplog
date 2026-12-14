"""Auto-detection of FordPass plug sensor and charge log on the vehicle device."""
from __future__ import annotations

from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ford_triplog.vehicle_identity import (
    FordTriplogVehicleIdentity,
    async_detect_vehicle_charge_log_entity,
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
