"""Compact location labels for the Triplog panel.

  python -m pytest test/test_location_label.py -v
"""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog" / "location_label.py"
_SPEC = importlib.util.spec_from_file_location("ft_location_label", _PATH)
label = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(label)
short = label.short_location

UZNACH = (
    "Migros, 4, Wiesentalstrasse, Uznaberg, Uznach, Wahlkreis See-Gaster, "
    "St. Gallen, 8730, Schweiz / Suisse / Svizzera / Svizra"
)
SCHAENIS = (
    "Säumergutstrasse, Rathausplatz, Schänis, Wahlkreis See-Gaster, "
    "St. Gallen, 8718, Schweiz / Suisse / Svizzera / Svizra"
)


class ShortLocationTests(unittest.TestCase):
    def test_short_labels_unchanged(self):
        for text in ("Home", "Zuhause", "Wiesentalstrasse 4, 8730 Uznach", "IONITY, A1, 8000 Zürich"):
            with self.subTest(text=text):
                self.assertEqual(short(text, "fallback"), text)

    def test_field_strings_from_2026_12_12(self):
        self.assertEqual(short(UZNACH), "Migros, Wiesentalstrasse 4, 8730 Uznach")
        self.assertEqual(short(SCHAENIS), "Säumergutstrasse, 8718 Schänis")

    def test_condensed_label_preferred_over_fallback_when_city_known(self):
        self.assertEqual(
            short(UZNACH, "Wiesentalstrasse 4, 8730 Uznach"),
            "Migros, Wiesentalstrasse 4, 8730 Uznach",
        )

    def test_fallback_used_when_city_unknown(self):
        munich = "12, Marienplatz, Altstadt, München, Oberbayern, Bayern, 80331, Deutschland"
        self.assertEqual(short(munich, "Marienplatz 12, 80331 München"), "Marienplatz 12, 80331 München")
        self.assertEqual(short(munich), "Marienplatz 12, 80331")

    def test_german_district(self):
        # Nominatim puts the house number before the road.
        text = "5, Hauptstraße, Musterdorf, Landkreis Rosenheim, Bayern, 83022, Deutschland"
        self.assertEqual(short(text), "Hauptstraße 5, 83022 Musterdorf")

    def test_empty_values(self):
        for text in (None, "", "   "):
            with self.subTest(text=text):
                self.assertIsNone(short(text))
        self.assertEqual(short(None, "Home"), "Home")

    def test_never_longer_than_input(self):
        for text in (UZNACH, SCHAENIS):
            self.assertLess(len(short(text)), len(text))


if __name__ == "__main__":
    unittest.main()
