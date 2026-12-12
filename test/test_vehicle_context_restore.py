"""The selected vehicle survives a Home Assistant restart.

Runs without Home Assistant (minimal stubs):
  python -m pytest test/test_vehicle_context_restore.py -v
"""
from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog"
SENT: list[tuple] = []


def _install_stubs() -> None:
    def ensure(name: str) -> types.ModuleType:
        module = sys.modules.get(name)
        if module is None:
            module = types.ModuleType(name)
            sys.modules[name] = module
        return module

    ensure("homeassistant")
    core = ensure("homeassistant.core")
    if not hasattr(core, "HomeAssistant"):
        core.HomeAssistant = object
    if not hasattr(core, "callback"):
        core.callback = lambda func: func
    ensure("homeassistant.helpers")
    dispatcher = types.ModuleType("homeassistant.helpers.dispatcher")
    dispatcher.async_dispatcher_send = lambda hass, signal, *args: SENT.append((signal, args))
    dispatcher.async_dispatcher_connect = lambda *args, **kwargs: (lambda: None)
    sys.modules["homeassistant.helpers.dispatcher"] = dispatcher

    pkg = types.ModuleType("ft_ctx_pkg")
    pkg.__path__ = [str(SRC)]
    sys.modules["ft_ctx_pkg"] = pkg


_install_stubs()
ctx = importlib.import_module("ft_ctx_pkg.vehicle_context")
DOMAIN = importlib.import_module("ft_ctx_pkg.const").DOMAIN


class FakeHass:
    def __init__(self) -> None:
        self.data: dict = {}

    def load_vehicle(self, vehicle_id: int) -> None:
        """Mirror __init__.async_setup_entry: register runtime, then ensure context."""
        self.data.setdefault(DOMAIN, {})[f"entry{vehicle_id}"] = {"vehicle_id": vehicle_id}
        ctx.ensure_vehicle_context(self, vehicle_id)


def selected(hass: FakeHass) -> int | None:
    return ctx.get_selected_vehicle_id(hass)


class VehicleContextRestoreTests(unittest.TestCase):
    def setUp(self) -> None:
        SENT.clear()

    def test_without_restore_lowest_vehicle_is_default(self):
        hass = FakeHass()
        hass.load_vehicle(2)
        hass.load_vehicle(1)
        self.assertEqual(selected(hass), 1)

    def test_restored_vehicle_already_loaded(self):
        hass = FakeHass()
        for vehicle_id in (1, 2, 3):
            hass.load_vehicle(vehicle_id)
        self.assertTrue(ctx.restore_selected_vehicle_id(hass, 2))
        self.assertEqual(selected(hass), 2)
        hass.load_vehicle(4)  # a later vehicle must not take over
        self.assertEqual(selected(hass), 2)

    def test_restored_vehicle_loads_later(self):
        hass = FakeHass()
        hass.load_vehicle(1)  # owner of the shared select
        self.assertFalse(ctx.restore_selected_vehicle_id(hass, 3))
        self.assertEqual(selected(hass), 1)
        hass.load_vehicle(2)
        self.assertEqual(selected(hass), 1)
        hass.load_vehicle(3)
        self.assertEqual(selected(hass), 3)
        self.assertIn(
            (ctx.SIGNAL_VEHICLE_CONTEXT_UPDATED, (3,)), SENT
        )

    def test_user_choice_after_start_wins_over_pending_restore(self):
        hass = FakeHass()
        hass.load_vehicle(1)
        hass.load_vehicle(2)
        ctx.restore_selected_vehicle_id(hass, 3)
        ctx.set_selected_vehicle_id(hass, 2)  # user picks a vehicle
        hass.load_vehicle(3)
        self.assertEqual(selected(hass), 2)

    def test_restore_ignored_after_manual_choice(self):
        hass = FakeHass()
        hass.load_vehicle(1)
        hass.load_vehicle(2)
        ctx.set_selected_vehicle_id(hass, 2)
        # e.g. owner entry reload re-creates the select entity
        self.assertFalse(ctx.restore_selected_vehicle_id(hass, 1))
        self.assertEqual(selected(hass), 2)

    def test_removed_vehicle_keeps_default(self):
        hass = FakeHass()
        hass.load_vehicle(1)
        hass.load_vehicle(2)
        ctx.restore_selected_vehicle_id(hass, 9)  # vehicle no longer exists
        self.assertEqual(selected(hass), 1)

    def test_invalid_restored_value_is_ignored(self):
        hass = FakeHass()
        hass.load_vehicle(1)
        for value in (None, "abc", ""):
            self.assertFalse(ctx.restore_selected_vehicle_id(hass, value))
        self.assertEqual(selected(hass), 1)


if __name__ == "__main__":
    unittest.main()
