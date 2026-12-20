"""Version schemes: 2.N.N up to 2.9, calendar versions from 2027.1.0."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_version import build_pattern


class ReleaseVersionTest(unittest.TestCase):
    def matches(self, version: str, build: str) -> bool:
        return re.search(build_pattern(version), f'BUILD: Final = "{build}"') is not None

    def test_legacy_versions(self):
        self.assertTrue(self.matches("2.9.0-beta.4", "29004"))
        self.assertTrue(self.matches("2.8.1", "28101"))
        self.assertFalse(self.matches("2.9.0", "28011"))

    def test_calendar_versions(self):
        self.assertTrue(self.matches("2027.1.0", "20270101"))
        self.assertTrue(self.matches("2027.1.0b1", "20270101"))
        self.assertTrue(self.matches("2027.1.1rc2", "20270112"))
        self.assertTrue(self.matches("2027.12.0", "20271201"))
        self.assertFalse(self.matches("2027.1.0", "20270201"))
        self.assertFalse(self.matches("2027.1.0", "2027011"[:6]))

    def test_invalid_versions(self):
        for version in ("2027.13.0", "2027.01.0", "2027.1.0-beta.1", "3.0.0", "2027.1"):
            with self.subTest(version=version), self.assertRaises(AssertionError):
                build_pattern(version)


if __name__ == "__main__":
    unittest.main()
