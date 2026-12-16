"""Ford Triplog

Outside temperature and preconditioning context per trip (2.9 preview).

* Outside temperature comes from an optional, user-selected Home Assistant
  entity (temperature sensor or weather entity). Ford does not expose the
  vehicle's own ambient temperature for every platform (e.g. Explorer EV/MEB).
* Preconditioning is auto-detected from the FordPass remote-start entities
  (``remotestartstatus`` = Active/Inactive, ``remotestartcountdown`` = remaining
  minutes). The FordPass ``RC Start`` switch also mirrors "climatise now" from
  the vehicle menu, so the status is evaluated only around the trip start.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from math import isfinite
from typing import Any, Callable

from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
# Terrain height from the Copernicus DEM GLO-90 (90 m grid).
OPEN_METEO_ELEVATION_URL = "https://api.open-meteo.com/v1/elevation"
OPEN_METEO_TIMEOUT_SECONDS = 8

# A finished preconditioning session still counts for the next trip when the
# trip starts within this window after the session ended.
PRECONDITIONING_GRACE = timedelta(minutes=15)

_INVALID = {"", "unknown", "unavailable", "none", "null"}
_ACTIVE = {"active", "on", "true", "running", "1"}
_PLUG_CONNECTED = {"connected", "plugged", "on", "true", "1"}
_PLUG_DISCONNECTED = {"disconnected", "unplugged", "off", "false", "0"}

_REMOTE_START_STATUS_TOKEN = "remotestartstatus"
_REMOTE_START_COUNTDOWN_TOKEN = "remotestartcountdown"


def _token(value: Any) -> str:
    return "".join(c for c in str(value or "").lower() if c.isalnum())


def _to_celsius(value: Any, unit: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(number):
        return None
    unit_text = str(unit or "°C").strip().lower().replace(" ", "")
    if unit_text in ("°f", "f", "fahrenheit"):
        number = (number - 32) * 5 / 9
    elif unit_text in ("k", "kelvin"):
        number -= 273.15
    elif unit_text not in ("°c", "c", "celsius", "°"):
        return None
    if not -60 <= number <= 70:
        return None
    return round(number, 1)


def read_outside_temperature_c(state: State | None) -> float | None:
    """Read °C from a temperature sensor or a weather entity."""
    if state is None:
        return None
    if state.entity_id.startswith("weather."):
        attrs = state.attributes
        return _to_celsius(
            attrs.get("temperature"),
            attrs.get("temperature_unit") or "°C",
        )
    if str(state.state).strip().lower() in _INVALID:
        return None
    return _to_celsius(
        state.state, state.attributes.get("unit_of_measurement") or "°C"
    )


def open_meteo_params(latitude: Any, longitude: Any) -> dict[str, str] | None:
    """Request parameters; coordinates rounded to ~1 km for privacy."""
    try:
        lat, lon = float(latitude), float(longitude)
    except (TypeError, ValueError):
        return None
    if not (isfinite(lat) and isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    if lat == 0 and lon == 0:
        return None
    return {
        "latitude": f"{lat:.2f}",
        "longitude": f"{lon:.2f}",
        "current": "temperature_2m",
        "temperature_unit": "celsius",
    }


def parse_open_meteo(payload: Any) -> float | None:
    if not isinstance(payload, dict):
        return None
    current = payload.get("current")
    if not isinstance(current, dict):
        return None
    return _to_celsius(current.get("temperature_2m"), "°C")


async def async_open_meteo_temperature(
    session: Any, latitude: Any, longitude: Any
) -> float | None:
    """Current 2 m air temperature at the vehicle position, or None."""
    params = open_meteo_params(latitude, longitude)
    if params is None or session is None:
        return None
    try:
        async with asyncio.timeout(OPEN_METEO_TIMEOUT_SECONDS):
            async with session.get(OPEN_METEO_URL, params=params) as response:
                if response.status != 200:
                    _LOGGER.debug("Open-Meteo HTTP %s", response.status)
                    return None
                return parse_open_meteo(await response.json(content_type=None))
    except Exception as err:  # noqa: BLE001 - network data is best-effort
        _LOGGER.debug("Open-Meteo lookup failed: %s", err)
        return None


def elevation_params(latitude: Any, longitude: Any) -> dict[str, str] | None:
    """Request parameters for the terrain height.

    Rounded to 3 decimals (about 100 m): finer than that adds nothing on a
    90 m elevation grid, while 2 decimals (about 1 km, as for the
    temperature) would shift the height by tens of metres in hilly terrain.
    """
    base = open_meteo_params(latitude, longitude)
    if base is None:
        return None
    lat, lon = float(latitude), float(longitude)
    return {"latitude": f"{lat:.3f}", "longitude": f"{lon:.3f}"}


def parse_elevation(payload: Any) -> float | None:
    if not isinstance(payload, dict):
        return None
    values = payload.get("elevation")
    if not isinstance(values, list) or not values:
        return None
    try:
        value = float(values[0])
    except (TypeError, ValueError):
        return None
    if not isfinite(value) or not -500 <= value <= 9000:
        return None
    return round(value)


async def async_open_meteo_elevation(
    session: Any, latitude: Any, longitude: Any
) -> float | None:
    """Terrain height in metres at the vehicle position, or None."""
    params = elevation_params(latitude, longitude)
    if params is None or session is None:
        return None
    try:
        async with asyncio.timeout(OPEN_METEO_TIMEOUT_SECONDS):
            async with session.get(
                OPEN_METEO_ELEVATION_URL, params=params
            ) as response:
                if response.status != 200:
                    _LOGGER.debug("Open-Meteo elevation HTTP %s", response.status)
                    return None
                return parse_elevation(await response.json(content_type=None))
    except Exception as err:  # noqa: BLE001 - network data is best-effort
        _LOGGER.debug("Open-Meteo elevation lookup failed: %s", err)
        return None


def plug_connected(state: State | None) -> bool | None:
    if state is None:
        return None
    value = str(state.state).strip().lower()
    if value in _PLUG_CONNECTED:
        return True
    if value in _PLUG_DISCONNECTED:
        return False
    return None


def _remote_start_active(state: State | None) -> bool | None:
    if state is None:
        return None
    value = str(state.state).strip().lower()
    if value in _INVALID:
        return None
    return value in _ACTIVE


def _minutes(delta: timedelta) -> float:
    return round(max(delta.total_seconds(), 0) / 60, 1)


def detect_remote_start_entities(
    hass: HomeAssistant, reference_entity_id: str | None
) -> tuple[str | None, str | None]:
    """Find FordPass remote-start status/countdown on the vehicle device."""
    if not reference_entity_id:
        return None, None
    registry = er.async_get(hass)
    reference = registry.async_get(reference_entity_id)
    device_id = getattr(reference, "device_id", None)
    if not device_id:
        return None, None
    status = countdown = None
    for entry in er.async_entries_for_device(registry, device_id):
        if not entry.entity_id.startswith("sensor."):
            continue
        tokens = (_token(entry.entity_id), _token(entry.unique_id),
                  _token(entry.translation_key))
        if any(t.endswith(_REMOTE_START_STATUS_TOKEN) for t in tokens):
            status = entry.entity_id
        elif any(t.endswith(_REMOTE_START_COUNTDOWN_TOKEN) for t in tokens):
            countdown = entry.entity_id
    return status, countdown


class TripClimateTracker:
    """Track preconditioning sessions and capture trip climate snapshots."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        temperature_entity: str | None,
        use_open_meteo: bool = False,
        session: Any = None,
        plug_entity: str | None,
        remote_start_status_entity: str | None,
        remote_start_countdown_entity: str | None,
    ) -> None:
        self.hass = hass
        self.temperature_entity = temperature_entity or None
        self.use_open_meteo = bool(use_open_meteo)
        self.session = session
        self.plug_entity = plug_entity or None
        self.status_entity = remote_start_status_entity or None
        self.countdown_entity = remote_start_countdown_entity or None
        self._unsub: Callable[[], None] | None = None
        self._active_since: datetime | None = None
        self._plugged_during_active: bool | None = None
        self._last_session: dict[str, Any] | None = None

    @property
    def enabled(self) -> bool:
        return bool(
            self.temperature_entity or self.use_open_meteo or self.status_entity
        )

    @callback
    def async_start(self) -> None:
        status = self.hass.states.get(self.status_entity) if self.status_entity else None
        if _remote_start_active(status):
            self._active_since = status.last_changed
            self._plugged_during_active = self._plug_now()
        entities = [e for e in (self.status_entity, self.plug_entity) if e]
        if entities:
            self._unsub = async_track_state_change_event(
                self.hass, entities, self._handle_event
            )

    @callback
    def async_stop(self) -> None:
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _plug_now(self) -> bool | None:
        if not self.plug_entity:
            return None
        return plug_connected(self.hass.states.get(self.plug_entity))

    @callback
    def _handle_event(self, event: Event) -> None:
        entity_id = event.data.get("entity_id")
        new_state: State | None = event.data.get("new_state")
        now = dt_util.utcnow()
        if entity_id == self.plug_entity:
            if self._active_since is not None and plug_connected(new_state):
                self._plugged_during_active = True
            return
        if entity_id != self.status_entity:
            return
        active = _remote_start_active(new_state)
        if active and self._active_since is None:
            self._active_since = new_state.last_changed if new_state else now
            self._plugged_during_active = self._plug_now()
        elif active is False and self._active_since is not None:
            self._last_session = {
                "start": self._active_since,
                "end": new_state.last_changed if new_state else now,
                "plugged": self._plugged_during_active,
            }
            self._active_since = None
            self._plugged_during_active = None

    def temperature_c(self) -> float | None:
        if not self.temperature_entity:
            return None
        return read_outside_temperature_c(self.hass.states.get(self.temperature_entity))

    async def async_temperature(
        self, latitude: Any, longitude: Any
    ) -> tuple[float | None, str | None]:
        """Open-Meteo at the vehicle position first, then the HA entity."""
        if self.use_open_meteo:
            value = await async_open_meteo_temperature(self.session, latitude, longitude)
            if value is not None:
                return value, "open_meteo"
        value = self.temperature_c()
        return value, (self.temperature_entity if value is not None else None)

    async def async_elevation(self, latitude: Any, longitude: Any) -> float | None:
        """Terrain height via Open-Meteo (only when Open-Meteo is enabled)."""
        if not self.use_open_meteo:
            return None
        return await async_open_meteo_elevation(self.session, latitude, longitude)

    async def async_start_snapshot(self, latitude: Any, longitude: Any) -> dict[str, Any]:
        result = self.start_snapshot()
        (value, source), elevation = await asyncio.gather(
            self.async_temperature(latitude, longitude),
            self.async_elevation(latitude, longitude),
        )
        result["start_outside_temp_c"] = value
        result["outside_temp_source"] = source
        result["start_elevation_m"] = elevation
        return result

    async def async_end_snapshot(self, latitude: Any, longitude: Any) -> dict[str, Any]:
        (value, source), elevation = await asyncio.gather(
            self.async_temperature(latitude, longitude),
            self.async_elevation(latitude, longitude),
        )
        return {
            "end_outside_temp_c": value,
            "end_outside_temp_source": source,
            "end_elevation_m": elevation,
        }

    def start_snapshot(self) -> dict[str, Any]:
        """Climate context at ignition ON."""
        now = dt_util.utcnow()
        result: dict[str, Any] = {
            "start_outside_temp_c": self.temperature_c(),
            "outside_temp_source": self.temperature_entity,
        }

        plug_state = (
            self.hass.states.get(self.plug_entity) if self.plug_entity else None
        )
        connected = plug_connected(plug_state)
        result["start_plug_connected"] = connected
        if connected is False and plug_state is not None:
            result["unplugged_minutes_before_start"] = _minutes(
                now - plug_state.last_changed
            )

        if not self.status_entity:
            return result

        session_start = session_end = None
        plugged = None
        if self._active_since is not None:
            session_start, plugged = self._active_since, self._plugged_during_active
        elif self._last_session and now - self._last_session["end"] <= PRECONDITIONING_GRACE:
            session_start = self._last_session["start"]
            session_end = self._last_session["end"]
            plugged = self._last_session["plugged"]

        result["preconditioned"] = session_start is not None
        if session_start is not None:
            result["preconditioning_minutes"] = _minutes(
                (session_end or now) - session_start
            )
            result["preconditioning_on_grid"] = plugged
            result["preconditioning_running_at_start"] = session_end is None
            if self.countdown_entity and session_end is None:
                countdown = self.hass.states.get(self.countdown_entity)
                try:
                    result["preconditioning_remaining_minutes"] = round(
                        float(countdown.state), 1
                    ) if countdown else None
                except (TypeError, ValueError):
                    result["preconditioning_remaining_minutes"] = None
        return result

    def end_snapshot(self) -> dict[str, Any]:
        return {"end_outside_temp_c": self.temperature_c()}
