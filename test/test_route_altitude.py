"""Route points keep the phone altitude for an elevation profile."""
import importlib.util
from pathlib import Path
from unittest import TestCase

spec = importlib.util.spec_from_file_location(
    "route_quality",
    Path(__file__).resolve().parents[1] / "custom_components/ford_triplog/route_quality.py",
)
quality = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quality)


class RouteAltitudeTests(TestCase):
    def test_phone_altitude_and_vertical_accuracy(self):
        # Pixel 9 in Cham, 16.12.2026: altitude 478 m, vertical accuracy 1 m.
        result = quality.normalize_tracker_attributes(
            {"gps_accuracy": 11, "altitude": 478.0, "vertical_accuracy": 1, "speed": 2, "course": 91}
        )
        self.assertEqual(result["altitude"], 478.0)
        self.assertEqual(result["vertical_accuracy"], 1.0)

    def test_unknown_vertical_accuracy_is_dropped(self):
        result = quality.normalize_tracker_attributes({"altitude": 471.0, "vertical_accuracy": 0})
        self.assertEqual(result["altitude"], 471.0)
        self.assertNotIn("vertical_accuracy", result)

    def test_fordpass_capital_altitude_and_nonsense_are_ignored(self):
        self.assertNotIn("altitude", quality.normalize_tracker_attributes({"Altitude": 0.0}))
        self.assertNotIn("altitude", quality.normalize_tracker_attributes({"altitude": 12000}))
        self.assertNotIn("altitude", quality.normalize_tracker_attributes({"altitude": "unknown"}))
