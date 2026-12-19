"""Fixtures for tests that run Ford Triplog inside a real Home Assistant.

These tests need `pytest-homeassistant-custom-component` (Python 3.14 for
Home Assistant 2026.6+) and run separately from `test/`, whose tests stub
Home Assistant modules:

    python -m pytest tests_ha -q -o asyncio_mode=auto
"""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

pytest_plugins = ["pytest_homeassistant_custom_component"]


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Give every test its own config directory and SQLite database."""
    return hass_tmp_config_dir


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/ford_triplog in every test."""
    yield


class _ClockedAsyncio:
    """asyncio stand-in whose timed waits advance the frozen test clock.

    The coordinator polls with ``asyncio.sleep`` and waits for fresh GPS with
    ``asyncio.wait_for``. The test clock also freezes the event loop's clock,
    so such waits never end on their own. These versions move the clock
    forward by the waited time and return at once.
    """

    def __init__(self, freezer) -> None:
        self._freezer = freezer

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, delay=0, result=None):
        if delay:
            self._freezer.tick(timedelta(seconds=delay))
        await asyncio.sleep(0)
        return result

    async def wait_for(self, aw, timeout):
        """Give the awaitable a few loop turns, else time out on the test clock."""
        task = asyncio.ensure_future(aw)
        for _ in range(20):
            if task.done():
                return task.result()
            await asyncio.sleep(0)
        if timeout is None:
            return await task
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        if timeout > 0:
            self._freezer.tick(timedelta(seconds=timeout))
        raise TimeoutError


PLACES = {
    (47.2267, 8.8184): ("Bahnhofplatz", "8640", "Rapperswil-Jona"),
    (47.2000, 8.9700): ("Hauptstrasse", "8717", "Benken"),
    (47.2253, 8.9826): ("Bahnhofstrasse", "8730", "Uznach"),
}


@pytest.fixture(autouse=True)
def offline_services(monkeypatch):
    """Answer geocoding and OSRM locally.

    aiohttp resolves names through pycares, which bypasses pytest-socket and
    runs into real network timeouts. Fixed answers keep the tests fast and
    deterministic.
    """
    from custom_components.ford_triplog import geo, osrm_client

    async def reverse_geocode(self, latitude, longitude):
        if latitude is None or longitude is None:
            return None
        place = PLACES.get((round(latitude, 4), round(longitude, 4)))
        if place is None:
            return None
        road, postcode, city = place
        return {
            "display": f"{road}, {postcode} {city}, Schweiz",
            "road": road, "house_number": None, "postcode": postcode,
            "city": city, "state": "St. Gallen", "country": "Schweiz",
            "latitude": latitude, "longitude": longitude,
        }

    async def osrm_offline(self, url):
        raise osrm_client.FordTriplogOSRMConnectionError("offline in tests")

    monkeypatch.setattr(geo.FordTriplogGeo, "reverse_geocode", reverse_geocode)
    monkeypatch.setattr(osrm_client.FordTriplogOSRMClient, "_async_get_json", osrm_offline)


@pytest.fixture
def clocked_sleep(monkeypatch, freezer):
    """Let coordinator sleeps advance the frozen clock instead of blocking."""
    import importlib
    import pkgutil

    import custom_components.ford_triplog as component

    clocked = _ClockedAsyncio(freezer)
    for info in pkgutil.iter_modules(component.__path__):
        if info.name == "coordinator" or info.name.startswith("coordinator_"):
            module = importlib.import_module(f"{component.__name__}.{info.name}")
            if getattr(module, "asyncio", None) is asyncio:
                monkeypatch.setattr(module, "asyncio", clocked)


# --- Shared helpers -------------------------------------------------------

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    async_fire_time_changed,
)

from custom_components.ford_triplog.const import (  # noqa: E402
    CONF_CHARGING, CONF_IGNITION, CONF_ODOMETER, CONF_SMART_TRIP, CONF_SOC,
    CONF_TRACKER, DOMAIN,
)

VEHICLE = {
    CONF_IGNITION: "sensor.test_car_ignition",
    CONF_ODOMETER: "sensor.test_car_odometer",
    CONF_TRACKER: "device_tracker.test_car",
    CONF_SOC: "sensor.test_car_soc",
    CONF_CHARGING: "sensor.test_car_charging",
}
HOME = (47.2267, 8.8184)
UZNACH = (47.2253, 8.9826)


class Car:
    """Drives the vehicle entities that Ford Triplog listens to."""

    def __init__(self, hass: HomeAssistant, freezer) -> None:
        self.hass = hass
        self.freezer = freezer
        self.state = {"ignition": "OFF", "odometer": 1000.0, "soc": 50,
                      "charging": "NOT_CHARGING", "position": HOME}

    def write(self) -> None:
        lat, lon = self.state["position"]
        now = dt_util.utcnow().isoformat()
        self.hass.states.async_set(VEHICLE[CONF_IGNITION], self.state["ignition"])
        self.hass.states.async_set(VEHICLE[CONF_ODOMETER], str(self.state["odometer"]),
                                   {"unit_of_measurement": "km"})
        self.hass.states.async_set(VEHICLE[CONF_SOC], str(self.state["soc"]),
                                   {"unit_of_measurement": "%"})
        self.hass.states.async_set(VEHICLE[CONF_CHARGING], self.state["charging"])
        self.hass.states.async_set(VEHICLE[CONF_TRACKER], "not_home",
                                   {"latitude": lat, "longitude": lon,
                                    "gps_accuracy": 5, "last_seen": now})

    async def set(self, **changes) -> None:
        self.state.update(changes)
        self.write()
        await self.hass.async_block_till_done()

    async def wait(self, seconds: float) -> None:
        """Advance the clock, firing Home Assistant timers on the way."""
        step = 30.0
        remaining = seconds
        while remaining > 0:
            delta = min(step, remaining)
            self.freezer.tick(timedelta(seconds=delta))
            async_fire_time_changed(self.hass, dt_util.utcnow())
            await self.hass.async_block_till_done()
            remaining -= delta


async def setup_vehicle(hass: HomeAssistant, car: Car, **options):
    """Create a vehicle through the config flow and return its runtime data."""
    await hass.config.async_set_time_zone("Europe/Zurich")
    car.write()
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result.get("step_id") == "new_vehicle", result
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**VEHICLE, CONF_SMART_TRIP: False, **options},
    )
    assert result["type"] == "create_entry", result
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[-1]
    return entry, hass.data[DOMAIN][entry.entry_id]
