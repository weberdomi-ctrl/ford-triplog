"""2.9 preview: outside temperature and preconditioning per trip.

  python -m pytest test/test_trip_climate_r29.py -v
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

NOW = datetime(2026, 12, 15, 7, 0, tzinfo=timezone.utc)


def _stub_homeassistant() -> None:
    ha = types.ModuleType("homeassistant")
    core = types.ModuleType("homeassistant.core")
    core.Event = core.HomeAssistant = core.State = object
    core.callback = lambda func: func
    helpers = types.ModuleType("homeassistant.helpers")
    er = types.ModuleType("homeassistant.helpers.entity_registry")
    event = types.ModuleType("homeassistant.helpers.event")
    event.async_track_state_change_event = lambda hass, entities, cb: (lambda: None)
    util = types.ModuleType("homeassistant.util")
    dt = types.ModuleType("homeassistant.util.dt")
    dt.utcnow = lambda: NOW
    dt.now = lambda: NOW
    util.dt = dt
    helpers.entity_registry = er
    for name, module in {
        "homeassistant": ha, "homeassistant.core": core,
        "homeassistant.helpers": helpers,
        "homeassistant.helpers.entity_registry": er,
        "homeassistant.helpers.event": event,
        "homeassistant.util": util, "homeassistant.util.dt": dt,
    }.items():
        sys.modules.setdefault(name, module)


_stub_homeassistant()
_PATH = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog" / "trip_climate.py"
_SPEC = importlib.util.spec_from_file_location("ft_trip_climate", _PATH)
climate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(climate)


class FakeState:
    def __init__(self, entity_id, state, attributes=None, last_changed=NOW):
        self.entity_id = entity_id
        self.state = state
        self.attributes = attributes or {}
        self.last_changed = last_changed


class FakeStates:
    def __init__(self):
        self.items = {}

    def get(self, entity_id):
        return self.items.get(entity_id)

    def set(self, state):
        self.items[state.entity_id] = state


class FakeHass:
    def __init__(self):
        self.states = FakeStates()


STATUS = "sensor.fordpass_x_remotestartstatus"
COUNTDOWN = "sensor.fordpass_x_remotestartcountdown"
PLUG = "sensor.fordpass_x_elvehplug"
TEMP = "sensor.outside"


def make_tracker(hass):
    tracker = climate.TripClimateTracker(
        hass, temperature_entity=TEMP, plug_entity=PLUG,
        remote_start_status_entity=STATUS, remote_start_countdown_entity=COUNTDOWN,
    )
    tracker.async_start()
    return tracker


def event(state):
    return types.SimpleNamespace(data={"entity_id": state.entity_id, "new_state": state})


class TemperatureTests(unittest.TestCase):
    def test_sensor_celsius_and_fahrenheit(self):
        read = climate.read_outside_temperature_c
        self.assertEqual(read(FakeState(TEMP, "-3.46", {"unit_of_measurement": "°C"})), -3.5)
        self.assertEqual(read(FakeState(TEMP, "32", {"unit_of_measurement": "°F"})), 0.0)
        self.assertIsNone(read(FakeState(TEMP, "unavailable", {"unit_of_measurement": "°C"})))
        self.assertIsNone(read(FakeState(TEMP, "45", {"unit_of_measurement": "%"})))

    def test_weather_entity(self):
        state = FakeState("weather.home", "cloudy", {"temperature": 2.4, "temperature_unit": "°C"})
        self.assertEqual(climate.read_outside_temperature_c(state), 2.4)


class FakeResponse:
    def __init__(self, status, payload):
        self.status, self.payload = status, payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        return self.payload


class FakeSession:
    def __init__(self, status=200, payload=None, error=None):
        self.status, self.payload, self.error = status, payload, error
        self.calls = []

    def get(self, url, params=None):
        self.calls.append((url, params))
        if self.error:
            raise self.error
        return FakeResponse(self.status, self.payload)


class OpenMeteoTests(unittest.TestCase):
    def test_params_rounded(self):
        params = climate.open_meteo_params(47.18234, 8.93311)
        self.assertEqual((params["latitude"], params["longitude"]), ("47.18", "8.93"))
        self.assertIsNone(climate.open_meteo_params(None, 8.9))
        self.assertIsNone(climate.open_meteo_params(0, 0))
        self.assertIsNone(climate.open_meteo_params(95, 8.9))

    def test_lookup_and_fallback(self):
        hass = FakeHass()
        hass.states.set(FakeState(TEMP, "4.6", {"unit_of_measurement": "°C"}))
        session = FakeSession(payload={"current": {"temperature_2m": -1.3}})
        tracker = climate.TripClimateTracker(
            hass, temperature_entity=TEMP, use_open_meteo=True, session=session,
            plug_entity=None, remote_start_status_entity=None,
            remote_start_countdown_entity=None,
        )
        value, source = asyncio.run(tracker.async_temperature(47.18, 8.93))
        self.assertEqual((value, source), (-1.3, "open_meteo"))

        tracker.session = FakeSession(error=OSError("offline"))
        self.assertEqual(asyncio.run(tracker.async_temperature(47.18, 8.93)), (4.6, TEMP))

        tracker.session = FakeSession(status=500)
        self.assertEqual(asyncio.run(tracker.async_temperature(47.18, 8.93)), (4.6, TEMP))

    def test_elevation_params_and_parse(self):
        params = climate.elevation_params(47.18234, 8.93311)
        self.assertEqual(params, {"latitude": "47.182", "longitude": "8.933"})
        self.assertIsNone(climate.elevation_params(0, 0))
        self.assertEqual(climate.parse_elevation({"elevation": [431.6]}), 432)
        self.assertIsNone(climate.parse_elevation({"elevation": []}))
        self.assertIsNone(climate.parse_elevation({"elevation": ["nan"]}))
        self.assertIsNone(climate.parse_elevation({"elevation": [12000]}))
        self.assertIsNone(climate.parse_elevation(None))

    def test_elevation_only_with_open_meteo(self):
        hass = FakeHass()
        session = FakeSession(payload={"elevation": [498.0]})
        tracker = climate.TripClimateTracker(
            hass, temperature_entity=None, use_open_meteo=False, session=session,
            plug_entity=None, remote_start_status_entity=None,
            remote_start_countdown_entity=None,
        )
        self.assertIsNone(asyncio.run(tracker.async_elevation(47.18, 8.93)))
        self.assertEqual(session.calls, [])
        tracker.use_open_meteo = True
        self.assertEqual(asyncio.run(tracker.async_elevation(47.18, 8.93)), 498)
        self.assertEqual(session.calls[0][0], climate.OPEN_METEO_ELEVATION_URL)
        tracker.session = FakeSession(error=OSError("offline"))
        self.assertIsNone(asyncio.run(tracker.async_elevation(47.18, 8.93)))

    def test_disabled_uses_entity_only(self):
        hass = FakeHass()
        hass.states.set(FakeState(TEMP, "4.6", {"unit_of_measurement": "°C"}))
        session = FakeSession(payload={"current": {"temperature_2m": -1.3}})
        tracker = climate.TripClimateTracker(
            hass, temperature_entity=TEMP, use_open_meteo=False, session=session,
            plug_entity=None, remote_start_status_entity=None,
            remote_start_countdown_entity=None,
        )
        snap = asyncio.run(tracker.async_end_snapshot(47.18, 8.93))
        self.assertEqual(snap["end_outside_temp_c"], 4.6)
        self.assertEqual(session.calls, [])


class PreconditioningTests(unittest.TestCase):
    def setUp(self):
        self.hass = FakeHass()
        self.hass.states.set(FakeState(TEMP, "1.0", {"unit_of_measurement": "°C"}))
        self.hass.states.set(FakeState(STATUS, "Inactive"))
        self.hass.states.set(FakeState(COUNTDOWN, "0.0"))

    def test_running_on_grid_at_start(self):
        self.hass.states.set(FakeState(PLUG, "CONNECTED"))
        tracker = make_tracker(self.hass)
        active = FakeState(STATUS, "Active", last_changed=NOW - timedelta(minutes=20))
        self.hass.states.set(active)
        tracker._handle_event(event(active))
        self.hass.states.set(FakeState(COUNTDOWN, "10.0"))
        snap = tracker.start_snapshot()
        self.assertTrue(snap["preconditioned"])
        self.assertEqual(snap["preconditioning_minutes"], 20.0)
        self.assertTrue(snap["preconditioning_on_grid"])
        self.assertTrue(snap["preconditioning_running_at_start"])
        self.assertEqual(snap["preconditioning_remaining_minutes"], 10.0)
        self.assertEqual(snap["start_outside_temp_c"], 1.0)

    def test_finished_session_within_grace(self):
        unplugged = FakeState(PLUG, "DISCONNECTED", last_changed=NOW - timedelta(minutes=3))
        self.hass.states.set(FakeState(PLUG, "CONNECTED"))
        tracker = make_tracker(self.hass)
        tracker._handle_event(event(FakeState(STATUS, "Active", last_changed=NOW - timedelta(minutes=35))))
        tracker._handle_event(event(FakeState(STATUS, "Inactive", last_changed=NOW - timedelta(minutes=5))))
        self.hass.states.set(unplugged)
        snap = tracker.start_snapshot()
        self.assertTrue(snap["preconditioned"])
        self.assertEqual(snap["preconditioning_minutes"], 30.0)
        self.assertTrue(snap["preconditioning_on_grid"])
        self.assertFalse(snap["preconditioning_running_at_start"])
        self.assertFalse(snap["start_plug_connected"])
        self.assertEqual(snap["unplugged_minutes_before_start"], 3.0)

    def test_old_session_not_counted(self):
        self.hass.states.set(FakeState(PLUG, "DISCONNECTED"))
        tracker = make_tracker(self.hass)
        tracker._handle_event(event(FakeState(STATUS, "Active", last_changed=NOW - timedelta(hours=3))))
        tracker._handle_event(event(FakeState(STATUS, "Inactive", last_changed=NOW - timedelta(hours=2))))
        snap = tracker.start_snapshot()
        self.assertFalse(snap["preconditioned"])
        self.assertNotIn("preconditioning_minutes", snap)

    def test_from_battery(self):
        self.hass.states.set(FakeState(PLUG, "DISCONNECTED"))
        tracker = make_tracker(self.hass)
        tracker._handle_event(event(FakeState(STATUS, "Active", last_changed=NOW - timedelta(minutes=8))))
        snap = tracker.start_snapshot()
        self.assertTrue(snap["preconditioned"])
        self.assertFalse(snap["preconditioning_on_grid"])

    def test_no_entities(self):
        tracker = climate.TripClimateTracker(
            self.hass, temperature_entity=None, plug_entity=None,
            remote_start_status_entity=None, remote_start_countdown_entity=None,
        )
        self.assertFalse(tracker.enabled)
        snap = tracker.start_snapshot()
        self.assertIsNone(snap["start_outside_temp_c"])
        self.assertNotIn("preconditioned", snap)


if __name__ == "__main__":
    unittest.main()
