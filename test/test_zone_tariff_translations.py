"""Charging-zone tariff screens are fully translated (#130).

  python -m pytest test/test_zone_tariff_translations.py -v
"""
from __future__ import annotations

import ast
import json
import re
import string
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog"
FLOW = ROOT / "config_flow.py"
LANGUAGES = {
    "strings": ROOT / "strings.json",
    "en": ROOT / "translations" / "en.json",
    "de": ROOT / "translations" / "de.json",
    "pl": ROOT / "translations" / "pl.json",
}
ZONE_STEPS = (
    "zone_tariff_settings", "zone_tariff_vehicle", "zone_tariff_edit",
    "zone_tariff_values", "zone_seasonal_menu", "zone_seasonal_period",
)
ZONE_METHODS = {f"async_step_{step}" for step in ZONE_STEPS}
GERMAN = re.compile(
    r"[äöüÄÖÜß]|\b(Nicht|Noch|Fixpreis|Zurück|Saisonal\w*|Dynamisch|Ladeort|Fahrzeug|Tarif(?!f)\w*|Von|Bis|"
    r"Währung|Gültig|Preis\w*|Zählertyp|Energiesensor|Min\.)\b"
)


def _placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


class ZoneTariffTranslationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = {name: json.loads(path.read_text(encoding="utf-8")) for name, path in LANGUAGES.items()}
        tree = ast.parse(FLOW.read_text(encoding="utf-8"))
        cls.methods = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name in ZONE_METHODS | {"_async_zone_tariff_text"}
        }

    def test_no_hard_coded_german_in_zone_tariff_steps(self):
        self.assertEqual(set(self.methods) - {"_async_zone_tariff_text"}, ZONE_METHODS)
        for name in ZONE_METHODS:
            body = self.methods[name]
            body.body = [node for node in body.body if not (
                isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant)
            )]  # skip docstrings
            for node in ast.walk(body):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    with self.subTest(method=name, text=node.value):
                        self.assertIsNone(GERMAN.search(node.value))

    def test_english_defaults_match_translation_keys(self):
        helper = self.methods["_async_zone_tariff_text"]
        defaults = next(
            node for node in ast.walk(helper)
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "defaults"
        )
        keys = {key.value: value.value for key, value in zip(defaults.value.keys, defaults.value.values)}
        self.assertGreater(len(keys), 20)
        for language, data in self.data.items():
            common = data.get("common", {})
            for key, english in keys.items():
                with self.subTest(language=language, key=key):
                    translated = common.get(f"zone_tariff_{key}")
                    self.assertIsNotNone(translated)
                    self.assertEqual(_placeholders(translated), _placeholders(english))
            if language in ("en", "strings"):
                for key, english in keys.items():
                    self.assertEqual(common[f"zone_tariff_{key}"], english, key)

    def test_english_step_texts_are_english(self):
        for language in ("en", "strings"):
            steps = self.data[language]["options"]["step"]
            for step in ZONE_STEPS:
                values = json.dumps(steps.get(step, {}), ensure_ascii=False)
                with self.subTest(language=language, step=step):
                    self.assertIsNone(GERMAN.search(values), values)

    def test_no_leading_or_trailing_spaces(self):
        # Hassfest rejects translation strings with surrounding whitespace.
        def walk(value, path=""):
            if isinstance(value, dict):
                for key, item in value.items():
                    yield from walk(item, f"{path}.{key}")
            elif isinstance(value, str):
                yield path, value

        for language, data in self.data.items():
            for path, value in walk(data):
                with self.subTest(language=language, path=path):
                    self.assertEqual(value, value.strip())

    def test_meter_modes_have_labels(self):
        for language, data in self.data.items():
            for mode in ("auto", "session", "total"):
                with self.subTest(language=language, mode=mode):
                    self.assertIn(f"zone_tariff_meter_{mode}", data["common"])


if __name__ == "__main__":
    unittest.main()
