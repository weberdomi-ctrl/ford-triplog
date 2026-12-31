"""Hint in Home Assistant's repairs while the default capacity is unconfirmed.

New vehicles start with the capacity of the Explorer (77 kWh). For any other
vehicle this gives wrong energy and consumption without an error message.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_BATTERY_CAPACITY,
    CONF_VEHICLE_NAME,
    CONF_VEHICLE_TEST_ALIAS,
    DEFAULT_BATTERY_CAPACITY_KWH,
    DOMAIN,
)

_LEARN_MORE = (
    "https://github.com/weberdomi-ctrl/ford-triplog/blob/main/"
    "docs/configuration.md#battery-capacity"
)


def _issue_id(entry: ConfigEntry) -> str:
    return f"battery_capacity_default_{entry.entry_id}"


def capacity_is_unconfirmed(entry: ConfigEntry) -> bool:
    """Return whether the vehicle still uses the default nobody saved.

    The setup writes the default to the entry data; saving the general
    settings writes the value to the options, also if it stays at 77 kWh.
    """
    if CONF_BATTERY_CAPACITY in entry.options:
        return False
    if entry.data.get(CONF_VEHICLE_TEST_ALIAS):
        return False
    return (
        entry.data.get(CONF_BATTERY_CAPACITY, DEFAULT_BATTERY_CAPACITY_KWH)
        == DEFAULT_BATTERY_CAPACITY_KWH
    )


@callback
def async_update_battery_capacity_hint(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Show the hint, or remove it once the capacity was saved."""
    if not capacity_is_unconfirmed(entry):
        async_remove_battery_capacity_hint(hass, entry)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        _issue_id(entry),
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="battery_capacity_default",
        translation_placeholders={
            "vehicle": str(
                entry.options.get(CONF_VEHICLE_NAME)
                or entry.data.get(CONF_VEHICLE_NAME)
                or entry.title
            ),
            "capacity": f"{DEFAULT_BATTERY_CAPACITY_KWH:g}",
        },
        learn_more_url=_LEARN_MORE,
    )


@callback
def async_remove_battery_capacity_hint(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Remove the hint of this vehicle."""
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))
