"""The panel script URL changes with the script content (cache busting)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from custom_components.ford_triplog.const import BUILD
from custom_components.ford_triplog.panel import _script_version

from .conftest import Car, setup_vehicle

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "custom_components" / "ford_triplog" / "frontend" / "logbook.js"
)


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-16 12:00:00+00:00")
    return Car(hass, freezer)


def test_script_version_uses_content_hash(tmp_path) -> None:
    script = tmp_path / "logbook.js"
    script.write_text("one")
    first = _script_version(script)
    script.write_text("two")
    assert first != _script_version(script)
    assert first.startswith(f"{BUILD}-")
    assert _script_version(tmp_path / "missing.js") == str(BUILD)


async def test_registered_panel_url_contains_hash(hass, car) -> None:
    await setup_vehicle(hass, car)
    panel = hass.data["frontend_panels"]["ford-triplog-logbook"]
    module_url = panel.config["_panel_custom"]["module_url"]
    digest = hashlib.sha256(SCRIPT.read_bytes()).hexdigest()[:10]
    assert module_url.endswith(f"?v={BUILD}-{digest}")
