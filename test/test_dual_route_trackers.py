"""Regression checks for the two-phone route selection."""
import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import TestCase

from test_osrm_chunk_guard_beta7_r10 import quality
from test_trip_start_position_beta7_r1 import ACTUAL, OFF, STALE, parked, parking, phone_point, stable_vehicle

source = Path(__file__).resolve().parents[1] / "custom_components/ford_triplog/route_tracker.py"
module = ast.parse(source.read_text())
tracker = next(node for node in module.body if isinstance(node, ast.ClassDef))
tracker.body = [
    node for node in tracker.body
    if getattr(node, "name", None) in {
        "_point_time", "_select_tracker_candidate", "_coordinate_from_point",
        "_route_points_for_trace",
        "get_last_point", "get_recent_points",
    }
]
import logging

namespace = dict(TRACE_START_MAX_DELAY_SECONDS=120, Any=Any, datetime=datetime, timezone=timezone, distance_m=quality.distance_m,
                 _LOGGER=logging.getLogger("test"))
exec(compile(ast.Module(body=[tracker], type_ignores=[]), str(source), "exec"), namespace)
Tracker = namespace["FordTriplogRouteTracker"]
select = Tracker._select_tracker_candidate
route_points = Tracker._route_points_for_trace


def point(minute, longitude):
    return dict(timestamp=f"2026-12-07T10:{minute:02}:00+00:00", latitude=47, longitude=longitude)


class DualRouteTrackerTests(TestCase):
    def test_secondary_wins_when_primary_stays_home(self):
        start, end = point(0, 8), point(10, 8.10)
        primary = [point(1, 8), point(9, 8.0001)]
        secondary = [point(1, 8.001), point(9, 8.099)]
        self.assertEqual(select({"a": primary, "b": secondary}, start, end, ["a", "b"]),
                         ("b", secondary))

    def test_primary_wins_when_both_match(self):
        start, end = point(0, 8), point(10, 8.10)
        trace = [point(1, 8.001), point(9, 8.099)]
        self.assertEqual(select({"a": trace, "b": trace}, start, end, ["a", "b"]),
                         ("a", trace))

    def test_stationary_round_trip_and_out_of_window_points_are_rejected(self):
        start, end = point(0, 8), point(10, 8)
        stationary = [point(1, 8), point(9, 8.0001), point(11, 8.10)]
        self.assertEqual(select({"a": stationary}, start, end, ["a", "b"]), (None, []))

    def test_stale_vehicle_end_uses_trace_matching_odometer(self):
        # Live 16.12.2026: FordPass reported the charger position at ignition
        # OFF; the phone drove 34 km home. Without the odometer distance the
        # trace is rejected, with it the phone trace is used.
        start, stale_end = point(0, 8), point(30, 8)
        home = [point(1, 8.001), point(15, 8.2), point(29, 8.45)]  # ~34 km
        parked = [point(1, 8), point(29, 8.0001)]
        self.assertEqual(select({"a": parked, "b": home}, start, stale_end, ["a", "b"]),
                         (None, []))
        self.assertEqual(select({"a": parked, "b": home}, start, stale_end, ["a", "b"], 34.0),
                         ("b", home))

    def test_stale_end_rejects_trace_with_wrong_length(self):
        start, stale_end = point(0, 8), point(30, 8)
        short = [point(1, 8.001), point(29, 8.05)]  # ~4 km, odometer says 34
        self.assertEqual(select({"a": short}, start, stale_end, ["a"], 34.0), (None, []))

    def test_stale_start_and_end_use_only_trace_matching_odometer(self):
        # FordPass stuck at the charger: start and end both there, the
        # Pixel drove 34 km elsewhere, the other phone stayed at home.
        stale = point(0, 7.5)
        stale_end = point(30, 7.5)
        pixel = [point(1, 8.0), point(15, 8.2), point(29, 8.45)]
        home = [point(1, 9.0), point(29, 9.0001)]
        self.assertEqual(
            select({"a": home, "b": pixel}, stale, stale_end, ["a", "b"], 34.0),
            ("b", pixel),
        )

    def test_two_matching_traces_are_ambiguous(self):
        stale, stale_end = point(0, 7.5), point(30, 7.5)
        one = [point(1, 8.0), point(29, 8.45)]
        two = [point(1, 9.0), point(29, 9.45)]
        self.assertEqual(
            select({"a": one, "b": two}, stale, stale_end, ["a", "b"], 34.0),
            (None, []),
        )

    def test_stale_start_is_corrected_from_a_trace_covering_the_start(self):
        stale, stale_end = point(0, 7.5), point(30, 7.5)
        pixel = [point(1, 8.0), point(29, 8.45)]
        points, correction = route_points(stale, stale_end, pixel)
        self.assertEqual(points, pixel)
        self.assertEqual(correction, pixel[0])

    def test_late_phone_fix_keeps_the_vehicle_start(self):
        # Live 17.12.2026: start at home was right; the Pixel's first fix came
        # 2 km later and must not move the trip start.
        home, stale_end = point(0, 8.0), point(40, 8.0)
        pixel = [point(4, 8.03), point(39, 8.6)]
        points, correction = route_points(home, stale_end, pixel)
        self.assertIsNone(correction)
        self.assertEqual(points, [home, *pixel])

    def test_round_trip_without_odometer_movement_keeps_strict_check(self):
        start, end = point(0, 8), point(30, 8)
        away = [point(1, 8.001), point(29, 8.3)]
        self.assertEqual(select({"a": away}, start, end, ["a"], 0.4), (None, []))

    def test_parking_fallback_uses_only_the_matching_phone_pre_stop(self):
        tracker = Tracker()
        tracker._uses_two_trackers = lambda: True
        tracker._source_entities = lambda: ["primary", "secondary"]
        tracker.active_trip_id = None
        tracker.paused_trip_id = "trip"
        tracker._source_rejected_trip_id = None
        start = phone_point(120, lat=STALE[0], lon=STALE[1])
        first = phone_point(115, lat=STALE[0], lon=STALE[1] + 0.0001)
        near_end = phone_point(12, lat=ACTUAL[0] + 0.00005)
        last = phone_point(3)
        tracker.points = [start]
        tracker._tracker_candidates = {
            "primary": [first, phone_point(2, lat=STALE[0], lon=STALE[1])],
            "secondary": [first, near_end, last, phone_point(-1)],
        }
        endpoint = dict(latitude=ACTUAL[0], longitude=ACTUAL[1])
        points = tracker.get_recent_points(end_state=endpoint, end_time=OFF)
        self.assertEqual(points, [first, near_end, last])
        self.assertEqual(tracker.get_last_point(end_state=endpoint, end_time=OFF), last)
        self.assertEqual(tracker.get_recent_points(2, end_state=endpoint, end_time=OFF), [near_end, last])
        self.assertIsNot(points[-1], last)

        snapshot = dict(parked(), source="vehicle_tracker_pending_ignition_off", gps_updated_at=None)
        result = parking.stabilize_parking_snapshot(
            snapshot, stable_vehicle(), OFF + timedelta(seconds=5),
            route_point=points[-1], route_points=points,
        )
        self.assertEqual(parking.coordinates(result), ACTUAL)
        self.assertEqual(result["source"], "parked_route_fix_corrob_pre_off")

        self.assertEqual(tracker.get_recent_points(), [])
        self.assertEqual(tracker.get_recent_points(end_state=dict(latitude=0, longitude=0), end_time=OFF), [])
        tracker._source_rejected_trip_id = "trip"
        self.assertIsNone(tracker.get_last_point(end_state=endpoint, end_time=OFF))

    def test_single_tracker_tail_does_not_require_an_endpoint(self):
        tracker = Tracker()
        tracker._uses_two_trackers = lambda: False
        tracker.points = [point(i, 8) for i in range(10)]
        self.assertEqual(tracker.get_recent_points(100), tracker.points[-8:])
        self.assertEqual(tracker.get_last_point(), tracker.points[-1])
        self.assertEqual(tracker.get_recent_points(0), [])
