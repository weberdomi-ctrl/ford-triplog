"""Vehicle-reported charging energy is checked against the SOC increase (#113).

  python -m pytest test/test_energy_plausibility.py -v
"""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog" / "energy_plausibility.py"
_SPEC = importlib.util.spec_from_file_location("ft_energy_plausibility", _PATH)
module = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(module)
plausible = module.plausible_vehicle_energy

# Ford Capri, usable capacity used for the SOC estimate in this test.
CAPRI_KWH = 77.0


def soc_energy(start: float, end: float, capacity: float = CAPRI_KWH) -> float:
    return round((end - start) / 100 * capacity, 2)


class EnergyPlausibilityTests(unittest.TestCase):
    def test_capri_stale_counter_rejected(self):
        # 03:00-09:58, SOC 53 -> 79 %, wallbox 18.63 kWh, Ford reported 0.5 kWh.
        self.assertFalse(plausible(0.5, soc_energy(53, 79), 26))

    def test_capri_transfer_log_rejected(self):
        # 15:00-16:01, SOC 73 -> 78 %, wallbox ~4 kWh, transfer log 1.0 kWh.
        self.assertFalse(plausible(1.0, soc_energy(73, 78), 5))

    def test_explorer_last_charge_accepted(self):
        # Ford Explorer, SOC 16 -> 87 %: Ford 53.5 kWh, SOC-based 54.67 kWh.
        self.assertTrue(plausible(53.5, 54.67, 71))

    def test_values_with_charging_losses_accepted(self):
        # Grid-side energy including losses is above the SOC estimate.
        self.assertTrue(plausible(23.0, soc_energy(53, 79), 26))

    def test_far_too_high_rejected(self):
        self.assertFalse(plausible(60.0, soc_energy(53, 79), 26))

    def test_boundaries(self):
        self.assertTrue(plausible(10.0, 20.0, 26))
        self.assertTrue(plausible(40.0, 20.0, 26))
        self.assertFalse(plausible(9.99, 20.0, 26))
        self.assertFalse(plausible(40.01, 20.0, 26))

    def test_small_soc_increase_not_judged(self):
        # 2 % SOC is too coarse to compare with.
        self.assertTrue(plausible(0.5, soc_energy(76, 78), 2))

    def test_missing_soc_estimate_accepts_positive_values(self):
        self.assertTrue(plausible(12.3, None, None))
        self.assertTrue(plausible(12.3, 0.0, 0))

    def test_non_positive_values_rejected(self):
        for value in (None, 0, 0.0, -1.0):
            with self.subTest(value=value):
                self.assertFalse(plausible(value, 20.0, 26))


import ast
import logging
from types import SimpleNamespace

_COORDINATOR = _PATH.parent / "coordinator.py"


def _load_update_method():
    tree = ast.parse(_COORDINATOR.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_update_charge_energy_values":
            node.decorator_list = []
            source = ast.unparse(node)
            break
    else:
        raise AssertionError("_update_charge_energy_values not found")

    def optional_float(value):
        try:
            return None if value is None else float(value)
        except (TypeError, ValueError):
            return None

    namespace = {
        "Charge": object,
        "optional_float": optional_float,
        "plausible_vehicle_energy": plausible,
        "_LOGGER": logging.getLogger("test_energy_plausibility"),
    }
    exec(source, namespace)
    return namespace["_update_charge_energy_values"]


class CoordinatorEnergySelectionTests(unittest.TestCase):
    update = staticmethod(_load_update_method())

    def run_update(self, start_soc, end_soc, fordpass=None, charging_status=None):
        owner = SimpleNamespace(
            battery_capacity=CAPRI_KWH,
            _snapshot_attribute=lambda snapshot, key: snapshot.get(key),
        )
        charge = SimpleNamespace(
            charge_id="c1", start_soc=start_soc, end_soc=end_soc,
            fordpass_last_charge={"energyConsumed": fordpass} if fordpass is not None else None,
            energy_added_kwh_charging_status=charging_status,
            charger_energy_output_kwh=None,
        )
        self.update(owner, charge)
        return charge

    def test_capri_stale_counter_falls_back_to_soc(self):
        with self.assertLogs("test_energy_plausibility", "WARNING"):
            charge = self.run_update(53, 79, charging_status=0.5)
        self.assertEqual(charge.energy_source, "soc_calculated")
        self.assertAlmostEqual(charge.energy_added_kwh, 20.02)
        # The rejected value stays visible for diagnosis.
        self.assertEqual(charge.energy_added_kwh_charging_status, 0.5)

    def test_implausible_last_charge_falls_back_to_charging_status(self):
        with self.assertLogs("test_energy_plausibility", "WARNING"):
            charge = self.run_update(53, 79, fordpass=1.0, charging_status=19.5)
        self.assertEqual(charge.energy_source, "charging_status")
        self.assertEqual(charge.energy_added_kwh, 19.5)

    def test_plausible_last_charge_keeps_priority(self):
        charge = self.run_update(53, 79, fordpass=19.8, charging_status=20.5)
        self.assertEqual(charge.energy_source, "ford_last_charge")
        self.assertEqual(charge.energy_added_kwh, 19.8)

    def test_small_soc_increase_keeps_vehicle_value(self):
        charge = self.run_update(76, 78, charging_status=0.5)
        self.assertEqual(charge.energy_source, "charging_status")


if __name__ == "__main__":
    unittest.main()
