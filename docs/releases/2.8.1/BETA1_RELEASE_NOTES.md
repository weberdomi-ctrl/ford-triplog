# Ford Triplog 2.8.1 Beta 1

**Pre-release for testing — not a stable release.**

Version `2.8.1-beta.1`, build `28101`. Based on stable `2.8.0` (build 28011).

## Fixed

- **Implausible vehicle charging energy (#113):** Vehicle-reported charging energy (Ford Last Charge or charging status) is now compared with the energy implied by the SOC increase. With an SOC increase of at least 5 %, a value below half or above twice the SOC-based energy is ignored, a warning is logged, and the next source is used, falling back to the SOC calculation. Example: a Ford Capri reported 0.5 kWh for a charge from 53 % to 79 % that the wallbox metered at 18.63 kWh. Energy from an external meter, a receipt or a manual entry keeps priority for costs. Stored charges are not changed.
- **German text on the charging-zone tariff screens (#130):** Settings → Home tariff → charging zones now show English or Polish text when Home Assistant uses those languages. A fixed tariff without a stored currency shows the default currency instead of CHF.

## Known limitations

- Some other option screens (place icons, insurance, payment intervals, user places) still contain German labels. They are planned for 2.9.

## Testing

1. Back up the Home Assistant configuration and `/config/.storage/ford_triplog/ford_triplog.db`.
2. Install `2.8.1-beta.1` (pre-release) and restart Home Assistant.
3. After a charge, check **Last charging session**: `energy_source`, `energy_added_kwh` and `energy_added_kwh_calculated`. If a vehicle value was ignored, the log contains `Ignoring implausible … energy for charge …`.
4. With Home Assistant in English, open Settings → Home tariff and select a charging zone; all labels should be English.

Full test suite: 187 tests passed.
