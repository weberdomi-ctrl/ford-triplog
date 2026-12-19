# Ford Triplog 2.9.0 Beta 3

**Pre-release for testing — not a stable release.**

Version `2.9.0-beta.3`, build `29003`. Based on the `2.9.0` development branch, which includes everything from `2.8.1-beta.1` (build 28101).

There are no published 2.9.0 Beta 1 or Beta 2 releases; those numbers were used by internal test builds.

## New

- **FordPass charge log (#142):** With a current FordPass integration, Ford Triplog detects the charge log sensor (`…_etl`) automatically. Charges of the last 7 days are matched to it: missing FordPass data is filled in, a charge that ended at unplugging gets the real end of the energy transfer, and charges that Ford Triplog missed (for example during a Home Assistant restart) are added.
- **Charging power curve (#147):** The FordPass charging power sensor (`…_elvehchargingpower`) is recorded for every charge. The panel shows the curve with peak and average power in the charge details, the **Last charging session** sensor exposes the summary and a reduced curve. When the Ford charging counter is clearly too low (for example after a pause or a counter reset), the energy from the curve is used instead. The panel then shows the source "charging curve".
- **Charge details in the panel:** Start and end, charging time without pauses, interruptions, SOC range, provider, address, energy and its source, billed energy, losses, price and costs.
- **Outside temperature and preconditioning per trip (#145, #148):** Optional outside temperature from a sensor, a weather entity or Open-Meteo at the vehicle position, at trip start and end, plus whether the car was preconditioned and for how long. With Open-Meteo enabled, the start and end elevation are stored as well. The trip details show "start → end (change)" for temperature and elevation. Settings → Vehicle sensors; Open-Meteo is off by default (see [privacy](https://github.com/weberdomi-ctrl/ford-triplog/blob/2.9.0/docs/privacy.md)).
- **Elevation profile (#153, #155, #156):** Route points keep the phone altitude. The panel draws an elevation profile above the route map, with ascent, descent, highest and lowest point; hovering the profile marks the position on the map and vice versa. Android reports altitude above the GPS ellipsoid (about 48 m above sea level in Switzerland); with Open-Meteo enabled, the profile is shifted to height above sea level. Only trips recorded with this version have a profile.
- **Zone names in the panel (#143):** Trips that start or end in a Home Assistant zone show the zone name, for example "Home → Work".

## Fixed

- **No trip while the vehicle is plugged in (#150):** Ignition on while charging (for example to heat the car at a fast charger) no longer starts a trip. The trip starts when the vehicle is unplugged.
- **Stale vehicle GPS at trip end (#151, #157):** FordPass sometimes keeps reporting an old parking position. The route now uses the phone trace when its length matches the odometer, and the trip end is taken from the last accurate phone point (up to 5 minutes before ignition off). A vehicle position that arrives up to 15 minutes after ignition off is used while the odometer is unchanged.
- **OSRM keeps good parts of a route (#154):** If one part of a long route cannot be matched to roads, the other parts stay road-matched and only that part is drawn as raw GPS. Rejected parts are split further, so for example only the drive inside an underground car park stays raw.
- **Idle trips are discarded (#152):** A trip with 0 km and less than 5 minutes, for example preconditioning or moving the car in the garage, is no longer archived.
- **Duplicate charge with a late FordPass "Last Charge" (#138):** A charge is no longer stored twice when FordPass reports it long after the end of the energy transfer.
- **Panel updates without Ctrl+F5 (#149):** The panel script URL changes with its content, so the browser loads a new panel after an update.

## Internal

- The coordinator is split into modules (`coordinator_*.py`) for trips, parking, charging and the charge log.
- A second test suite runs the integration in a real Home Assistant (`tests_ha/`).
- New data is stored in its own tables: `trip_climate` for temperature and elevation, `charge_power_curves` for the charging curve. Both are created and filled automatically at startup.

## Known limitations

- The elevation profile needs phone GPS with altitude (Home Assistant Companion App). Phones that only report a coarse network location (about 100 m accuracy) give no route and no profile.
- Charges, trips and routes recorded before this version are not changed. Wrong trip ends from earlier versions stay as they are.
- Some option screens still contain German labels.

## Testing

1. Back up the Home Assistant configuration and `/config/.storage/ford_triplog/ford_triplog.db`.
2. Install `2.9.0-beta.3` (pre-release) and restart Home Assistant.
3. The log should contain `Ford Triplog 2.9.0-beta.3 (build 29003) initialized` and, with a current FordPass integration, `charge-log capability detected` and `charging-power capability detected`.
4. Optional: Settings → Devices & services → Ford Triplog → Configure → Vehicle sensors → enable Open-Meteo for temperature and elevation.
5. After a trip, open the Triplog panel: trip details with temperature and elevation, the elevation profile above the map, a correct trip end.
6. After a charge: charge details with the charging curve, and `energy_source` in **Last charging session**.

Please report problems in the GitHub issues with the relevant log lines (Settings → System → Logs, filter `ford_triplog`).

Full test suite: 229 tests (`test/`) and 49 tests in a real Home Assistant (`tests_ha/`) passed.
