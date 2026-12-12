"""Plausibility check for vehicle-reported charging energy.

Some vehicles report charging energy that does not match the session: a
Ford Capri reported 0.5 kWh (a counter that never moved) for an AC charge
from 53 % to 79 % SOC that a wallbox metered at 18.63 kWh (issue #113).
Such values are compared with the energy implied by the SOC increase and
rejected when they are clearly off, so the SOC-based value is used instead.
"""

from __future__ import annotations

# Below this SOC increase the SOC-based estimate is too coarse (integer SOC
# steps) to judge a vehicle-reported value.
MIN_SOC_DELTA_PERCENT = 5.0

# Accepted ratio of vehicle-reported to SOC-based energy. The SOC estimate
# depends on the configured battery capacity and ignores charging losses,
# so the range is deliberately wide; it only rejects values that are off by
# a factor of two or more.
MIN_RATIO = 0.5
MAX_RATIO = 2.0


def plausible_vehicle_energy(
    reported_kwh: float | None,
    soc_energy_kwh: float | None,
    soc_delta_percent: float | None,
) -> bool:
    """Return True if a vehicle-reported energy value can be used.

    Non-positive values are never used. Without a usable SOC estimate
    (missing, or an SOC increase below MIN_SOC_DELTA_PERCENT) a positive
    value is accepted, because there is nothing reliable to compare with.
    """

    if reported_kwh is None or reported_kwh <= 0:
        return False
    if (
        soc_energy_kwh is None
        or soc_energy_kwh <= 0
        or soc_delta_percent is None
        or soc_delta_percent < MIN_SOC_DELTA_PERCENT
    ):
        return True
    ratio = reported_kwh / soc_energy_kwh
    return MIN_RATIO <= ratio <= MAX_RATIO
