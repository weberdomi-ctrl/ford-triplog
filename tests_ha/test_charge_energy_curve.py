"""Energy source: power curve beats a too-low Ford charging counter.

Live 19.12.2026, AC at home: 24 -> 68 %, about 10 kW for 2.6 h, a pause at
the accidental 60 % limit, then 39 min more. Ford counter 19.5 + 1.0 kWh,
power curve 32.1 kWh, SOC estimate 33.9 kWh.
"""
from __future__ import annotations

from custom_components.ford_triplog.charge import Charge
from custom_components.ford_triplog.coordinator import FordTriplogCoordinator


def _coordinator(curve_kwh):
    coordinator = FordTriplogCoordinator.__new__(FordTriplogCoordinator)
    coordinator.battery_capacity = 77.0
    coordinator._charge_power_energy_kwh = lambda _charge: curve_kwh
    return coordinator


def _charge(counter_kwh, start=24, end=68):
    charge = Charge()
    charge.charge_id = "20261219T121847"
    charge.start_soc = start
    charge.end_soc = end
    charge.fordpass_last_charge = None
    charge.energy_added_kwh_charging_status = counter_kwh
    charge.charger_energy_output_kwh = None
    return charge


def test_low_counter_uses_power_curve() -> None:
    charge = _charge(20.5)
    _coordinator(32.09)._update_charge_energy_values(charge)
    assert charge.energy_source == "power_curve"
    assert charge.energy_added_kwh == 32.09
    assert charge.energy_added_kwh_charging_status == 20.5


def test_matching_counter_is_kept() -> None:
    charge = _charge(31.0)
    _coordinator(32.09)._update_charge_energy_values(charge)
    assert charge.energy_source == "charging_status"
    assert charge.energy_added_kwh == 31.0


def test_without_curve_behaviour_is_unchanged() -> None:
    charge = _charge(20.5)
    _coordinator(None)._update_charge_energy_values(charge)
    # 20.5 vs SOC 33.9 kWh is within the existing plausibility band.
    assert charge.energy_source in {"charging_status", "soc_calculated"}


def test_implausible_curve_falls_back() -> None:
    charge = _charge(None)
    _coordinator(80.0)._update_charge_energy_values(charge)
    assert charge.energy_source == "soc_calculated"
