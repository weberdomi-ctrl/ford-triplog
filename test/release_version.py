"""Shared check for the integration version and build number.

Two schemes are valid:
- up to 2.9: ``2.N.N`` with optional ``-beta.N``; the build starts with the
  version digits (2.9.0 -> 290NN).
- from 2027.1.0 (calendar versioning like Home Assistant): ``YYYY.M.N``
  with optional ``bN`` or ``rcN``; the build is year, two-digit month and a
  running number (2027.1.0 -> 202701NN).
"""

from __future__ import annotations

import re

LEGACY = re.compile(r"^2\.\d+\.\d+(?:-beta\.\d+(?:-r\d+)?)?$")
CALVER = re.compile(r"^(?P<year>20\d{2})\.(?P<month>1[0-2]|[1-9])\.\d+(?:(?:b|rc)\d+)?$")


def build_pattern(version: str) -> str:
    """Regex the BUILD constant must match for this version."""
    calver = CALVER.match(version)
    if calver:
        return rf'BUILD: Final = "{calver["year"]}{int(calver["month"]):02d}\d{{2,}}"'
    if LEGACY.match(version):
        prefix = version.split("-", 1)[0].replace(".", "")
        return rf'BUILD: Final = "{prefix}\d+"'
    raise AssertionError(f"Version {version!r} follows neither 2.N.N nor YYYY.M.N")


def check_version(testcase, version: str, constants: str) -> None:
    testcase.assertIn(f'VERSION: Final = "{version}"', constants)
    testcase.assertRegex(constants, build_pattern(version))
