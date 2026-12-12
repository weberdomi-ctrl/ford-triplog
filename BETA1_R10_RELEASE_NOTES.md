# Ford Triplog 2.8.0 Beta 1 R10

**Pre-release for testing — not a stable release.**

Version `2.8.0-beta.1-r10`, build `28010`.
Previous pre-release: `2.8.0-beta.1-r9` (build 28009).

## New

- **Second phone for the Route Tracker (#114):** Optionally configure a secondary `device_tracker` per vehicle, for example when two people drive the same car. Points from both phones are collected during a trip. At the end of the trip, the trackers are checked in order (primary first), and the first trace that moved and matches the vehicle's start and end positions within 250 m is used. If neither matches, the route falls back to vehicle GPS. The parking GPS fallback works with two trackers.
- **Pence price sensors for GBP (#113):** Dynamic home tariffs in GBP now accept price sensors in `p/kWh`, `pence/kWh` and `GBX/kWh` (converted to GBP/kWh), as well as `£/kWh`. Pence units are only accepted when the tariff currency is GBP.
- **Vehicle selection survives restarts:** The shared vehicle selector keeps the selected vehicle after a Home Assistant restart, even when vehicles finish loading in a different order. The first restart after the update still shows the default vehicle, because nothing was stored before.

## Fixed

- Charging cost calculation no longer opens the SQLite database in the Home Assistant event loop. Zone tariffs are kept in memory and refreshed after every tariff change, with the previous direct read as a fallback.
- A failed or cancelled journey rebuild now logs the actual error instead of raising `NameError` (missing `asyncio` import).
- `strings.json` contains all keys that the options flow uses (route export, cost validation errors).

## Maintenance

- Old 2.7.0 beta release notes moved from the integration folder to `docs/releases/2.7.0`, so they are no longer installed with the integration.
- A single `Tests` workflow now runs the full test suite and basic lint checks on every push and pull request.

## Verification

- Full test suite: 162 tests passed.
- Dual phone tracking, cost calculation with the tariff cache and the persisted vehicle selection were tested on a live Home Assistant system with three vehicles. Charging costs before and after the tariff cache change were identical.

Please report issues on GitHub. GBP users: please test fixed and dynamic GBP tariffs and report the results in #113.
