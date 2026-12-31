"""Hint while a vehicle still uses the default battery capacity of 77 kWh."""
from __future__ import annotations

import pytest
from homeassistant.helpers import issue_registry as ir

from custom_components.ford_triplog.const import CONF_BATTERY_CAPACITY, DOMAIN

from .conftest import Car, setup_vehicle


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-31 10:00:00+00:00")
    return Car(hass, freezer)


def _hint(hass, entry):
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"battery_capacity_default_{entry.entry_id}"
    )


@pytest.mark.parametrize("capacity", [13.7, 77.0])
async def test_hint_until_the_capacity_is_saved(hass, car, capacity) -> None:
    entry, _ = await setup_vehicle(hass, car)
    issue = _hint(hass, entry)
    assert issue is not None
    assert issue.translation_placeholders["capacity"] == "77"

    # Saving the options confirms the value, also if it stays at 77 kWh.
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_BATTERY_CAPACITY: capacity}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _hint(hass, entry) is None


async def test_hint_disappears_with_the_vehicle(hass, car) -> None:
    entry, _ = await setup_vehicle(hass, car)
    assert _hint(hass, entry) is not None
    await hass.config_entries.async_unload(entry.entry_id)
    assert _hint(hass, entry) is None
