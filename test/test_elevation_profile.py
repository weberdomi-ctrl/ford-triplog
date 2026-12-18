"""Elevation profile from phone GPS altitude (Hirzel-like hill)."""
import importlib.util
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase

spec = importlib.util.spec_from_file_location(
    "elevation_profile",
    Path(__file__).resolve().parents[1] / "custom_components/ford_triplog/elevation_profile.py",
)
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)

START = datetime(2026, 12, 18, 6, 37, tzinfo=timezone.utc)


def route(altitudes, *, vertical=2.0, noise=0.0, seed=1):
    rng = random.Random(seed)
    return [
        {
            "timestamp": (START + timedelta(seconds=3 * i)).isoformat(),
            "latitude": 47.18 + i * 0.0005,
            "longitude": 8.95 - i * 0.0005,
            "gps_accuracy": 5,
            "altitude": altitude + rng.uniform(-noise, noise),
            "vertical_accuracy": vertical,
        }
        for i, altitude in enumerate(altitudes)
    ]


def hill():
    up = [420 + 3.15 * i for i in range(100)]     # 420 -> ~732 m
    down = [732 - 3.1 * i for i in range(100)]    # back to ~425 m
    return up + down


class ElevationProfileTests(TestCase):
    def test_hill_gives_ascent_descent_and_max(self):
        result = profile.build_profile([route(hill(), noise=3)])
        self.assertAlmostEqual(result["ascent_m"], 312, delta=15)
        self.assertAlmostEqual(result["descent_m"], 307, delta=15)
        self.assertAlmostEqual(result["max_m"], 732, delta=6)
        self.assertEqual(result["points"][0][0], 0.0)
        self.assertGreater(result["distance_km"], 10)

    def test_noisy_flat_road_has_no_phantom_metres(self):
        result = profile.build_profile([route([430.0] * 200, noise=4)])
        self.assertLess(result["ascent_m"] + result["descent_m"], 20)

    def test_inaccurate_points_are_ignored(self):
        points = route(hill(), noise=1) + route([2000.0] * 20, vertical=87.0, seed=2)
        result = profile.build_profile([points])
        self.assertLess(result["max_m"], 740)

    def test_missing_altitude_gives_no_profile(self):
        points = route(hill())
        for point in points:
            point.pop("altitude")
        self.assertIsNone(profile.build_profile([points]))

    def test_journey_profile_is_continuous(self):
        first = route([420.0 + i for i in range(50)])
        second = route([470.0 - i for i in range(50)], seed=3)
        result = profile.build_profile([first, second])
        distances = [p[0] for p in result["points"]]
        self.assertEqual(distances, sorted(distances))

    def test_long_trip_is_downsampled(self):
        result = profile.build_profile([route([430.0 + (i % 50) for i in range(2000)])])
        self.assertLessEqual(len(result["points"]), profile.MAX_PROFILE_POINTS + 1)


class DatumOffsetTests(TestCase):
    """Android altitude is above the ellipsoid (~48 m in Switzerland)."""

    def test_anchors_shift_profile_to_sea_level(self):
        parked = [420.0] * 10 + hill() + [425.0] * 10
        points = route([h + 48 for h in parked], noise=2)
        anchors = [
            (points[0]["latitude"], points[0]["longitude"], 420.0),
            (points[-1]["latitude"], points[-1]["longitude"], 425.0),
        ]
        result = profile.build_profile([points], anchors)
        self.assertAlmostEqual(result["datum_offset_m"], 48, delta=4)
        self.assertAlmostEqual(result["min_m"], 420, delta=6)
        self.assertAlmostEqual(result["max_m"], 732, delta=8)
        uncorrected = profile.build_profile([points])
        self.assertEqual(result["ascent_m"], uncorrected["ascent_m"])

    def test_without_anchors_profile_is_unchanged(self):
        result = profile.build_profile([route([h + 48 for h in hill()])])
        self.assertIsNone(result["datum_offset_m"])
        self.assertGreater(result["min_m"], 460)

    def test_far_or_disagreeing_anchors_are_ignored(self):
        points = route([h + 48 for h in hill()])
        far = [(46.0, 7.0, 420.0)]
        self.assertIsNone(profile.build_profile([points], far)["datum_offset_m"])
        disagree = [
            (points[0]["latitude"], points[0]["longitude"], 420.0),
            (points[-1]["latitude"], points[-1]["longitude"], 330.0),
        ]
        self.assertIsNone(profile.build_profile([points], disagree)["datum_offset_m"])

    def test_implausible_offset_is_ignored(self):
        points = route([h + 300 for h in hill()])
        anchors = [(points[0]["latitude"], points[0]["longitude"], 420.0)]
        self.assertIsNone(profile.build_profile([points], anchors)["datum_offset_m"])
