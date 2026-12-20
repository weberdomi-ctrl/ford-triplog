# Ford Triplog 2.8.0 — Stable Release (Build 28011)

Ford Triplog 2.8.0 adds the **Triplog sidebar panel**, support for a **second phone** in the Route Tracker, **European currencies** for home charging tariffs, and management of **custom receipt parser profiles**. It also keeps the selected vehicle across restarts and moves charging-cost lookups out of the Home Assistant event loop.

## Highlights

- **Triplog panel:** Home Assistant administrators get a **Triplog** entry in the sidebar. For the selected vehicle and day it shows:
  - summary tiles for distance, driving time, energy used, consumption, charged energy and charging cost;
  - a timeline of drives, stops and charges with compact addresses;
  - a map next to the timeline that opens with the whole journey, colors each drive like its timeline entry and shows a single drive's route on click;
  - a charge that is still running, refreshed every minute until it is saved to the history;
  - the vehicle picture from the vehicle integration (for example FordPass), where available.

  Charge costs and receipts, and stop title, category, location, note and cost, can be edited directly in the panel. The map offers light, dark and automatic styles plus Swiss aerial imagery.
- **Second phone for the Route Tracker (#114):** With the `device_tracker` source, an optional **Secondary GPS tracker** can be configured per vehicle, for example for two drivers. Points from both phones are recorded. At the end of a drive, the primary phone is checked first, then the secondary one. The first trace that moved and matches the vehicle's start and end positions within 250 m is used. If neither matches, the route falls back to vehicle GPS.
- **European currencies for home tariffs (#113):** A **Default currency** in the general settings applies to new fixed, seasonal and dynamic home tariffs and can be overridden per tariff. Dynamic price sensors are accepted in `<CURRENCY>/kWh` for the configured currency, `€/kWh` and `£/kWh`, and in minor units: `ct/kWh` for EUR, `Rp/kWh` for CHF and `p/kWh` (also `pence/kWh`, `GBX/kWh`) for GBP.
- **Receipt parser profiles:** **Settings → Parser profiles** lists custom profiles. Each can be viewed, edited as JSON rules, or deleted.
- **Vehicle selection survives restarts:** The shared vehicle selector restores the previously selected vehicle after a restart, also when vehicles finish loading in a different order. A vehicle chosen after the restart always takes priority.
- **Statistics dashboard template:** An optional Lovelace statistics dashboard is available in [`docs/examples/ford_triplog_statistics_dashboard.yaml`](https://github.com/weberdomi-ctrl/ford-triplog/blob/2.8.0_Stable/docs/examples/ford_triplog_statistics_dashboard.yaml). Removed in 2027.1.0; the Triplog panel shows these statistics.

## Fixes

- Zone charging tariffs are kept in memory and refreshed after every tariff change, so charging-cost calculation no longer opens the SQLite database in the Home Assistant event loop. If the cache is unavailable, the previous direct read is used as a fallback, so existing costs are never cleared because a tariff was not found.
- A failed or cancelled journey rebuild logs the actual error again instead of raising `NameError`.
- The options flow translation source (`strings.json`) contains all keys used by route export and cost validation.

## Field validation

- Three drives on 2026-12-12 with two phones in the car: the primary phone was selected each time, with OSRM confidence between 0.97 and 0.98.
- Charging costs of all stored sessions were recalculated with the tariff cache after a restart and were identical to the values before the change.
- The vehicle selection was restored after a restart, including the case where the stored vehicle finished loading after the selector.
- The panel was used on a live system with three vehicles, including a charge in progress.
- Automated tests: 169 tests run on every push and pull request.

## Known limitations

- Filtering of implausible first phone GPS points before OSRM matching is still open ([issue #101](https://github.com/weberdomi-ctrl/ford-triplog/issues/101)).
- An EV versus combustion-engine cost comparison is not included ([issue #75](https://github.com/weberdomi-ctrl/ford-triplog/issues/75)).
- GBP tariffs and pence price sensors have automated tests but are awaiting feedback from a UK user (#113).
- Costs are not converted between currencies.
- The panel requires an administrator account. Its map loads the MapLibre library from jsDelivr and map tiles from OpenFreeMap or, for aerial imagery, swisstopo. Your browser contacts these services while the map is shown. See [Privacy](docs/privacy.md).
- The secondary GPS tracker is only available for the `device_tracker` route source.

## Upgrade

1. Back up the Home Assistant configuration and `/config/.storage/ford_triplog/ford_triplog.db`, including stored receipts and documents.
2. Install `2.8.0` from **Settings → Marketplace** (Home Assistant 2026.11 or newer) or from HACS on older versions, then restart Home Assistant.
3. Check that the integration reports `2.8.0` (build `28011`). At INFO log level the startup message reads `Ford Triplog 2.8.0 (build 28011) initialized`.
4. Open the **Triplog** panel and reload the page once without cache (Ctrl+F5, or Cmd+Shift+R on a Mac) so the browser loads the new panel script.
5. The first restart after the upgrade shows the default vehicle in the shared vehicle selector, because no selection was stored before. Select your vehicle once; later restarts keep it.

No forced SQLite migration, vehicle-ID renumbering or rewriting of archived trips is required.

Please report unexpected behavior with anonymized logs and the Home Assistant and Ford Triplog versions.
