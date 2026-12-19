"""Ford Triplog can be set up through the config flow and unloaded again."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.ford_triplog.const import (
    CONF_CHARGING, CONF_IGNITION, CONF_ODOMETER, CONF_SOC, CONF_TRACKER, DOMAIN,
)

VEHICLE = {
    CONF_IGNITION: "sensor.test_car_ignition",
    CONF_ODOMETER: "sensor.test_car_odometer",
    CONF_TRACKER: "device_tracker.test_car",
    CONF_SOC: "sensor.test_car_soc",
    CONF_CHARGING: "sensor.test_car_charging",
}


def set_vehicle_states(hass: HomeAssistant, *, ignition="OFF", odometer=1000.0,
                       soc=50, charging="NOT_CHARGING", lat=47.2267, lon=8.8184) -> None:
    hass.states.async_set(VEHICLE[CONF_IGNITION], ignition)
    hass.states.async_set(VEHICLE[CONF_ODOMETER], str(odometer), {"unit_of_measurement": "km"})
    hass.states.async_set(VEHICLE[CONF_SOC], str(soc), {"unit_of_measurement": "%"})
    hass.states.async_set(VEHICLE[CONF_CHARGING], charging)
    hass.states.async_set(VEHICLE[CONF_TRACKER], "home", {"latitude": lat, "longitude": lon, "gps_accuracy": 5})


async def test_config_flow_creates_and_loads_vehicle(hass: HomeAssistant) -> None:
    set_vehicle_states(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "new_vehicle"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], VEHICLE)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is ConfigEntryState.LOADED
    assert any(state.entity_id.startswith("sensor.") for state in hass.states.async_all()
               if "triplog" in state.entity_id)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
