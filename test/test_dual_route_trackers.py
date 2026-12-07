"""Regression checks for the two-phone route selection."""
import ast
from datetime import datetime, timezone
from pathlib import Path
from unittest import TestCase

from test_osrm_chunk_guard_beta7_r10 import quality

source = Path(__file__).resolve().parents[1] / "custom_components/ford_triplog/route_tracker.py"
module = ast.parse(source.read_text())
tracker = next(node for node in module.body if isinstance(node, ast.ClassDef))
tracker.body = [
    node for node in tracker.body
    if getattr(node, "name", None) in {"_point_time", "_select_tracker_candidate"}
]
namespace = dict(datetime=datetime, timezone=timezone, distance_m=quality.distance_m)
exec(compile(ast.Module(body=[tracker], type_ignores=[]), str(source), "exec"), namespace)
select = namespace["FordTriplogRouteTracker"]._select_tracker_candidate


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
