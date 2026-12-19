"""Trip end when the vehicle GPS is stale or arrives late (live 18.12.2026).

Explorer: FordPass reported the morning parking spot at ignition OFF and no
newer fix; the phone trace ended at the Migros 600 m away.
JAC: the vehicle position at home arrived 306 s after ignition OFF, odometer
unchanged.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from custom_components.ford_triplog.coordinator import FordTriplogCoordinator

STOP = datetime(2026, 12, 18, 11, 13, 22, tzinfo=timezone.utc)
OFFICE = (47.2267, 8.8184)          # trip start and stale Ford position
SHOP = (47.2312, 8.8220)            # ~570 m away


class _Tracker:
    def __init__(self, point):
        self.point = point
        self.trace_start_correction = None

    def get_last_point(self, **_kwargs):
        return self.point[-1] if isinstance(self.point, list) else self.point

    def get_recent_points(self, _limit=8, **_kwargs):
        if isinstance(self.point, list):
            return self.point
        return [self.point] if self.point else []

    def reject_current_source(self, **_kwargs):
        raise AssertionError("route source must not be rejected")


def _coordinator(route_point):
    coordinator = FordTriplogCoordinator.__new__(FordTriplogCoordinator)
    coordinator.route_tracker = _Tracker(route_point)
    coordinator.current_trip = SimpleNamespace(
        trip_id="t", start_latitude=OFFICE[0], start_longitude=OFFICE[1],
        start_odometer=67450.0,
    )
    coordinator.trip_pause_data = None
    coordinator._trip_start_gps_original = None

    async def _address(state):
        return f"{state['latitude']},{state['longitude']}"

    coordinator._get_address = _address
    return coordinator


def _end_state():
    return {
        "odometer": "67451.0", "latitude": OFFICE[0], "longitude": OFFICE[1],
        "address": "Arbeit", "end_time": STOP,
        "gps_updated_at": (STOP - timedelta(hours=5)).isoformat(),
    }


def _phone(seconds_before_stop, position=SHOP, accuracy=6):
    return {
        "latitude": position[0], "longitude": position[1],
        "gps_accuracy": accuracy,
        "timestamp": (STOP - timedelta(seconds=seconds_before_stop)).isoformat(),
    }


async def test_stale_vehicle_end_uses_phone_trace_end() -> None:
    coordinator = _coordinator(_phone(90))
    result = await coordinator._validate_trip_end_gps(_end_state(), None)
    assert (result["latitude"], result["longitude"]) == SHOP
    assert result["address"] == f"{SHOP[0]},{SHOP[1]}"


async def test_old_or_inaccurate_trace_end_is_not_used() -> None:
    for point in (_phone(400), _phone(60, accuracy=80)):
        result = await _coordinator(point)._validate_trip_end_gps(_end_state(), None)
        assert (result["latitude"], result["longitude"]) == OFFICE


async def test_phone_left_at_start_is_not_used() -> None:
    near_start = (OFFICE[0] + 0.0005, OFFICE[1])  # ~55 m
    coordinator = _coordinator(_phone(30, position=near_start))
    result = await coordinator._validate_trip_end_gps(_end_state(), None)
    assert (result["latitude"], result["longitude"]) == OFFICE


async def test_late_vehicle_fix_with_same_odometer_is_parking_position() -> None:
    home = (47.1755, 8.9513)
    fresh = {
        "odometer": "67451.0", "latitude": home[0], "longitude": home[1],
        "address": "Home", "gps_updated_at": (STOP + timedelta(seconds=306)).isoformat(),
    }
    result = await _coordinator(None)._validate_trip_end_gps(_end_state(), fresh)
    assert (result["latitude"], result["longitude"]) == home
    assert result["address"] == "Home"


async def test_late_vehicle_fix_after_driving_on_is_rejected() -> None:
    fresh = {
        "odometer": "67455.0", "latitude": 47.1, "longitude": 8.9,
        "address": "Elsewhere", "gps_updated_at": (STOP + timedelta(seconds=306)).isoformat(),
    }
    result = await _coordinator(None)._validate_trip_end_gps(_end_state(), fresh)
    assert (result["latitude"], result["longitude"]) == OFFICE


async def test_last_point_without_fix_uses_previous_trace_point() -> None:
    """Live 19.12.: last Pixel point 75 s before OFF had gps_accuracy 0."""
    no_fix = {**_phone(75), "gps_accuracy": 0.0}
    coordinator = _coordinator([_phone(140), no_fix])
    result = await coordinator._validate_trip_end_gps(_end_state(), None)
    assert (result["latitude"], result["longitude"]) == SHOP
