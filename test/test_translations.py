"""Translation consistency checks for every pull request.

Catches the usual translation mistakes before they reach users:
- a key added to one language file but not the others,
- placeholders such as {currency} that differ between languages,
- German text in the English source files,
- whitespace that hassfest rejects,
- form fields without an English label,
- new hard-coded German text in user-facing Python modules.

  python -m pytest test/test_translations.py -v
"""
from __future__ import annotations

import ast
import json
import re
import string
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog"
FILES = {
    "strings": ROOT / "strings.json",
    "en": ROOT / "translations" / "en.json",
    "de": ROOT / "translations" / "de.json",
    "pl": ROOT / "translations" / "pl.json",
}

# Hard-coded German text in user-facing modules. These numbers may only go
# down: move the text to the translation files and lower the limit. Receipt
# parsers are not listed, because their German words are search patterns for
# reading German receipts, not text shown to users.
# Ratchet: hard-coded German texts per module may only go down. Every module
# not listed here, including new ones, must have none. Parser modules match
# German words on receipts and documents; they are listed so their count is
# watched too.
GERMAN_UI_TEXT_LIMITS = {
    "config_flow.py": 31,
    "expense_dialog.py": 12,
    "coordinator.py": 3,
    "sensor.py": 2,
    "expense_receipt_parser.py": 15,
    "financing_document.py": 3,
    "location_label.py": 1,
    "pending_charging_site_storage.py": 1,
    "receipt_parser.py": 2,
    "vehicle_document.py": 12,
    "vehicle_insurance.py": 20,
}

GERMAN = re.compile(
    r"[äöüÄÖÜß]|\b(und|oder|nicht|kein\w*|Fahrzeug\w*|Ladeort\w*|Zurück|Speichern|Löschen|"
    r"bearbeiten|auswählen|Einstellungen|Währung|Gültig|Ladung\w*|Fahrt\w*|Kosten|Monatlich|"
    r"Jährlich|Neue[rn]?|Noch|Tarif(?!f)\w*|Versicherung\w*|Steuer\w*|Büro|Geschäft)\b"
)


def _flatten(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _flatten(item, f"{path}.{key}" if path else key)
    else:
        yield path, value


def _placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def _german_ui_strings(path: Path) -> list[tuple[int, str]]:
    """String constants that look German, excluding docstrings and log calls."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skipped: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                and isinstance(body[0].value, ast.Constant):
            skipped.add(id(body[0].value))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "_LOGGER":
            skipped.update(id(child) for child in ast.walk(node))
    return sorted(
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and id(node) not in skipped and GERMAN.search(node.value)
    )


class TranslationFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = {name: json.loads(path.read_text(encoding="utf-8")) for name, path in FILES.items()}
        cls.flat = {name: dict(_flatten(data)) for name, data in cls.raw.items()}

    def test_all_languages_have_the_same_keys(self):
        source = set(self.flat["strings"])
        for language in ("en", "de", "pl"):
            keys = set(self.flat[language])
            with self.subTest(language=language):
                self.assertEqual(sorted(source - keys), [], f"missing in {language}.json")
                self.assertEqual(sorted(keys - source), [], f"only in {language}.json, not in strings.json")

    def test_strings_json_matches_english(self):
        self.assertEqual(self.flat["strings"], self.flat["en"])

    def test_placeholders_match(self):
        for language in ("en", "de", "pl"):
            for key, source in self.flat["strings"].items():
                translated = self.flat[language].get(key)
                if not isinstance(source, str) or not isinstance(translated, str):
                    continue
                with self.subTest(language=language, key=key):
                    self.assertEqual(_placeholders(translated), _placeholders(source))

    def test_english_has_no_german(self):
        for language in ("strings", "en"):
            for key, value in self.flat[language].items():
                if isinstance(value, str):
                    with self.subTest(language=language, key=key):
                        self.assertIsNone(GERMAN.search(value), value)

    def test_no_leading_or_trailing_whitespace(self):
        # hassfest rejects these.
        for language, values in self.flat.items():
            for key, value in values.items():
                if isinstance(value, str):
                    with self.subTest(language=language, key=key):
                        self.assertEqual(value, value.strip())


class FormFieldLabelTests(unittest.TestCase):
    def test_form_fields_have_english_labels(self):
        """Every field of a form with a literal step_id has an English label."""
        tree = ast.parse((ROOT / "config_flow.py").read_text(encoding="utf-8"))
        constants: dict[str, str] = {}
        for module in ("config_flow.py", "const.py", "currency.py"):
            for node in ast.walk(ast.parse((ROOT / module).read_text(encoding="utf-8"))):
                target = node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    else getattr(node, "target", None) if isinstance(node, ast.AnnAssign) else None
                value = getattr(node, "value", None)
                if isinstance(target, ast.Name) and isinstance(value, ast.Constant) \
                        and isinstance(value.value, str):
                    constants.setdefault(target.id, value.value)

        def key_of(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Name):
                return constants.get(node.id)
            return None

        steps = json.loads(FILES["en"].read_text(encoding="utf-8"))["options"]["step"]
        checked = 0
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            fields, step_ids = set(), set()
            for node in ast.walk(function):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if node.func.attr in ("Required", "Optional") and node.args:
                    if (field := key_of(node.args[0])):
                        fields.add(field)
                if node.func.attr == "async_show_form":
                    for keyword in node.keywords:
                        # Only literal step ids: helpers that receive the step id as a
                        # parameter cannot be resolved statically.
                        if keyword.arg == "step_id" and isinstance(keyword.value, ast.Constant):
                            step_ids.add(keyword.value.value)
            for step_id in step_ids:
                if step_id not in steps:
                    continue
                labels = steps[step_id].get("data", {})
                for field in sorted(fields):
                    checked += 1
                    with self.subTest(step=step_id, field=field, function=function.name):
                        self.assertIn(field, labels)
        self.assertGreater(checked, 100)


class HardCodedGermanTests(unittest.TestCase):
    def test_no_new_hard_coded_german_text(self):
        modules = sorted(path.name for path in ROOT.glob("*.py"))
        for module in modules:
            limit = GERMAN_UI_TEXT_LIMITS.get(module, 0)
            found = _german_ui_strings(ROOT / module)
            with self.subTest(module=module):
                listing = "\n".join(f"  line {line}: {text[:70]!r}" for line, text in found)
                self.assertLessEqual(
                    len(found), limit,
                    f"{module} has {len(found)} hard-coded German texts (limit {limit}). "
                    f"Move new user-facing text to the translation files.\n{listing}",
                )


if __name__ == "__main__":
    unittest.main()
