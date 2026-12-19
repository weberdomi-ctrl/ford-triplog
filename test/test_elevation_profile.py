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
