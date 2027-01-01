# Changelog

## Unreleased (2027.1.0)

### Added
- Charging curve for vehicles of the JAC connector that provide a charging power sensor (kW). The energy of the charge then comes from the curve instead of the battery level.
- Panel: a receipt attached under **Costs and receipts** is read with OCR right away (if OCR is switched on). Energy, total and currency are shown for review and only stored after **Apply**. Receipts attached earlier can be read there as well (#110).
- Receipt profile for chargeON (Switzerland, for example AMAG Energy charging parks).
- Options → Manage trips: recalculate trip energy and consumption with a corrected battery capacity, or delete trips in a date range; both can be undone in the panel's change log (#134).

### Changed
- Battery capacity: the setting now explains which value plug-in hybrids need and accepts tenths of a kWh. Home Assistant shows a hint while a vehicle still uses the default of 77 kWh that nobody saved (#140).
- Documentation: the README and `docs/privacy.md` list every external service and what it receives. Address lookups for trips and charges at OpenStreetMap Nominatim are now described correctly.
- The battery level at the end of a charge is the level when charging ended. FordPass reports the level at unplugging, which is lower after preheating.

### Fixed
- The switch **Enable Smart Trip** had no effect: short stops were always merged. Switched off, every ignition-off now ends the trip. If you switched it off earlier and still want merged trips, switch it on again.
- The end level of a charge stays at the level reached when the vehicle tops up briefly while preheating and is unplugged slightly lower (100 %, not 98 %).
- After repairing or deleting a trip or a charge, the sensors kept the old values until the next trip or charge.
- Attaching a receipt in the panel, or to a break in the options, from the Home Assistant app for Android: the file field now also names the file types, like the other receipt fields.
- The charging time was too short when FordPass moved the end of a charge from unplugging back to the end of charging: the time until unplugging was subtracted a second time. Existing charges show the correct time as well.
- A discarded trip without driving (0 km) was recovered again at every restart of Home Assistant until the next drive.
- Vehicles without their own GPS that use a phone as vehicle position: when the other person drives and that phone stays at home, the trip now ends where the driving phone is, and its route is kept. A charge after such a trip gets the same position, so the home tariff no longer applies away from home.
- *Repair charge*: a new position also updates the automatic zone tariff.
- Times and battery levels corrected with *Repair charge* were replaced by the FordPass values at the next start of Home Assistant.
- The panel showed a charging time of 0 min and one interruption too many when the vehicle stayed plugged in after charging.
- The end of a charge is reported in local time like its start (sensor attributes `end_time` used UTC).
- Times changed with *Repair trip* / *Repair charge* are stored in local time; UTC could move a trip or charge near midnight to the wrong day or month in the statistics.

### Removed
- The dashboard examples and templates in `docs/examples/` (statistics dashboard, starter dashboard, card examples); the Triplog panel replaces them. The sensors stay available for own dashboards.

## 2.9.0-beta.4 (pre-release, build 29004)

### Added
- Statistics tab in the Triplog panel: driving statistics per month, year or overall with comparisons, distance chart, longest trips, frequent routes and destinations, costs per km and a vehicle overview with a leasing mileage projection.
- Charging tab: charges, energy, costs, average price, losses, home and DC share, fastest and largest charges, charging locations and providers.
- Insights: consumption by outside temperature, trip length and elevation change, preconditioning below 10 °C, weekday/hour heatmap.
- Service `ford_triplog.backfill_trip_climate`: outside temperature and elevation for older trips from Open-Meteo; existing values are kept.
- Repair trips and charges in the panel (administrators): times, odometer, SOC, energy, costs and positions (map, zone, neighbouring trip), merge and delete charges, delete trips, rebuild a route from the Home Assistant recorder history; change log with undo.

### Changed
- Statistics are calculated in SQLite views with indexes on the start time.
See [2.9.0 Beta 4 release notes](docs/releases/2.9.0/BETA4_RELEASE_NOTES.md) and [Beta 3 release notes](docs/releases/2.9.0/BETA3_RELEASE_NOTES.md).

## 2.9.0-beta.2 (test build 29002)

### Added
- Optional checkbox "Outside temperature from Open-Meteo at vehicle position" under Settings → Vehicle sensors. At trip start and end Ford Triplog queries Open-Meteo (free, no API key) with the vehicle GPS position rounded to about 1 km. The selected temperature entity is used as fallback when the lookup fails.

## 2.9.0-beta.1 (test build 29001)

### Added
- Optional outside temperature source per vehicle (temperature sensor or weather entity) under Settings → Vehicle sensors. The temperature is stored at trip start and trip end, plus the average.
- Preconditioning context per trip, auto-detected from the FordPass remote-start entities: whether the vehicle was preconditioned before the trip, for how long, whether it was plugged in at the time (grid vs. battery), and the remaining remote-start time at ignition ON. A finished session still counts when the trip starts within 15 minutes.
- Plug state at trip start and minutes since unplugging.
- New trip details in the Triplog panel (outside temperature, preconditioning) and new columns in the trip CSV export.

## 2.8.0 (stable, build 28011)

### Added
- Triplog sidebar panel for administrators: day summary tiles, timeline of drives, stops and charges, map with the whole journey and a color per drive, live row for a charge in progress, vehicle picture, previous/next day navigation, compact addresses, and editing of charge costs, receipts and stops.
- Optional secondary GPS tracker per vehicle for the `device_tracker` route source (#114).
- Default currency for new home tariffs, European currency codes, and `p/kWh` / `pence/kWh` / `GBX/kWh` and `£/kWh` price sensors for GBP (#113).
- Management of custom receipt parser profiles (view, edit JSON rules, delete).
- Optional Lovelace statistics dashboard template.

### Changed
- The shared vehicle selector restores the previously selected vehicle after a restart.
- A single `Tests` workflow runs the full test suite and basic lint checks on every push and pull request.
- Old 2.7.0 beta release notes moved from the integration folder to `docs/releases/2.7.0`; 2.8.0 beta notes moved to `docs/releases/2.8.0`.

### Fixed
- Zone charging tariffs are cached in memory, so charging-cost calculation no longer opens SQLite in the event loop.
- Failed or cancelled journey rebuilds log the actual error instead of raising `NameError`.
- `strings.json` contains all keys used by route export and cost validation.

### Verification and scope
- Field-tested with two phones, three vehicles, a charge in progress and identical charging costs before and after the tariff cache change.
- Phone GPS start filtering (#101) and EV-vs-ICE cost comparison (#75) are not included.
- See [2.8.0 release notes](RELEASE_2.8.0.md).

## 2.7.0 (stable, build 27039)

### Highlights
- Dynamic per-vehicle and per-location charging tariffs, including ct/kWh and Rp/kWh, and optional external energy-meter accounting.
- More reliable parking GPS, OSRM geometry checks, and raw-GPS fallbacks.
- Charging pause/resume and physical unplug handling, with accurate energy-transfer duration.
- Shared-entity ownership and usability improvements across Beta 7.
- Downgrade expected delayed trip-end Ford GPS fallback messages to INFO.

### Verification and scope
- Live trip and charging behavior tested in Home Assistant; an external Tibber/evcc user reported matching charging figures.
- All 12 release-branch CI workflows passed; GitHub tag and release publication are tracked separately.
- Remaining GPS quality refinements and EV-vs-ICE cost comparison are deferred to 2.8.
- See [2.7.0 release notes](RELEASE_2.7.0.md).

## 2.7.0-beta.7-r10 (development candidate, build 27038)

### Fixed
- Reject individually implausible OSRM map-matching chunks instead of allowing a high-quality chunk to mask a near-zero-confidence chunk in the weighted result. The November 15, 2026 return drive had chunk confidences 0.002879 and 0.983847 but was incorrectly marked complete with overall 0.329868.
- Reject OSRM geometry with kilometre-scale straight-line jumps, including stitches between independently matched chunks.
- Apply the same geometry safeguard when reading previously archived OSRM routes. Bad cached matches fall back to GPS-derived display segments without rewriting original GPS points or recorded vehicle distance.
- Preserve disconnected raw GPS sections as separate LineStrings; do not interpolate roads across missing GPS observations.

### Verification
- Added automated field-replay and false-stitch regression tests, including a 4.37 km geometric jump and normally matched overlapping OSRM chunks.
- The independent parking-GPS verification and Ford charging-session logic are unchanged.
- Not yet a published pre-release. Validate in Home Assistant before publishing R10.


## 2.7.0-beta.7-r9 (pre-release candidate, build 27037)

### Fixed
- Separate the time energy transfer actually finishes (`completion_time`) from the later physical EV unplug event. Retain the physical plug-session end in the archived record for Ford Last Charge correlation and journey chronology (R7).
- Recover ignition-OFF parking anchors when the VIN-matched Ford GPS sensor has a valid near-OFF module timestamp but the phone route point was recorded 21–60 seconds before OFF. Keep strict OEM, phone accuracy, distance and odometer checks (R8).
- Display the verified completion time, rather than plug-out time, as the last charging end. Show energy-transfer duration in the last-charge sensor, charging history, averages and Journey summaries (R9).
- Expose `plug_out_time` and `plug_duration_seconds` separately for diagnostics. Older archived charges are calculated correctly at read time without a migration.

### Testing and limitations
- All development-branch CI checks passed; the overnight charging-duration fix was confirmed in Home Assistant (3 h 50 min 49 s active charging versus 16 h 14 min plugged in).
- FordPass last-charge reconciliation remains dependent on matching Ford data. GPS edge cases, live external-meter/dynamic-price charging and occasional OSRM start-of-route artifacts still need separate validation.
- **Pre-release only.** No SQLite schema migration or automatic rewriting of archived trip locations. See [Beta 7 R9 release notes](docs/releases/2.7.0/BETA7_R9_RELEASE_NOTES.md).


## 2.7.0-beta.7-r8 (development candidate, build 27036)

### Fixed
- Recover an ignition-OFF parking anchor when FordPass GPS JSON has a genuine GPS-module fix at the actual stop but the device_tracker still exposes coordinates from an earlier location.
- Allow a delayed phone route fix 21–60 seconds before OFF to corroborate the **independently timestamped OEM module position**, provided the phone fix is accurate, near-stationary and within 100 m, the OEM sample is within 15 seconds of OFF, and the odometer is stable.
- Keep the original 20-second limit for ordinary route/parking checks. Never trust post-OFF phone movement, a publication-only Ford timestamp, or a fresh HA observation timestamp as a substitute.
- Add diagnostic logging for rejected post-OFF OEM parking evidence and a Nov 12 Cham regression replay.

### Notes
- Existing parking snapshots are not rewritten retroactively.
- This is an R8 test candidate, not a stable release. Automated CI and a real parked-start follow-up are required.
- Includes the R7 charging unplug-end correction without modifying its behavior.

## 2.7.0-beta.7-r7 (development candidate, build 27035)

### Fixed
- Keep the physical EV unplug timestamp as the charging-session end for Ford vehicles with a plug-status sensor. The earlier COMPLETED event marks the end of energy transfer only.
- Preserve `completion_time` separately for transfer diagnostics and keep the non-plug-aware charging lifecycle unchanged.
- Prevent an early completion timestamp from causing Ford Last Charge correlation to reject an otherwise matching dataset (observed on November 10, 2026: transfer completed at 04:20, unplug at 06:38).
- Add an automated regression replay of the FordPass unplug and Last Charge data.

### Notes
- Existing archived charging sessions are not rewritten automatically.
- Actual Home Assistant charging/unplug events still require field validation before publishing this release.


## 2.7.0-beta.7-r6 (pre-release candidate, build 27034)

### Fixed
- Fix issue #96: a fresh single-vehicle setup may assign the first real vehicle ID 2, leaving the shared sensor, binary sensor and select platforms empty because they required ID 1. The loaded ConfigEntry now owns the shared entity set independently of SQLite vehicle ID, with stable ownership and re-homing after permanent owner removal.
- Clear stale insurance, road-tax and financing TCO unit labels when no current contract is available. Active contract units already follow stored currencies such as `EUR/month` or `CHF/month`; existing values are not converted.

### Included from Beta 7 R1–R5
- Safely verify the ignition-OFF parking anchor using genuine FordPass OEM GPS timestamps, accurate pre-OFF route evidence and stable odometer values.
- Preserve untrusted pending parking snapshots when GPS JSON and device_tracker update out of order; R5 can corroborate VIN-specific GPS JSON independently instead of waiting for the tracker.
- Keep unverified, stale and post-OFF phone positions from being mistaken for the next trip's parking start.

### Compatibility and testing
- No SQLite schema migration, vehicle-ID renumbering, or retroactive trip history changes.
- R6 tests and GitHub Actions checks passed. Field tests on the affected fresh-install setup and on multi-vehicle owner removal are still required.
- See [Beta 7 R6 release notes](https://github.com/weberdomi-ctrl/ford-triplog/releases/tag/2.7.0-beta.7-r6).


## 2.7.0-beta.3 (pre-release)

### Fixed
- New vehicle financing, insurance, road-tax and expense forms now preselect the Home Assistant currency (`hass.config.currency`) instead of hard-coded CHF.
- Existing stored currencies and explicitly recognized document currencies are preserved; no data migration or currency conversion is performed.


## 2.7.0-beta.2 (pre-release)

### Fixed
- Aligned `manifest.json` and `const.py` version to `2.7.0-beta.2`.
- TCO insurance, road-tax, financing and overview sensors now expose the stored currency instead of a hard-coded CHF unit.
- Financing contracts expose their individual currencies.
- Mixed-currency TCO totals are marked unavailable instead of presenting an unconverted sum as one currency. Currency conversion is not implemented.


## 2.7.0-beta.1 (pre-release)

### Added
- Dynamic charging tariff support using a Home Assistant electricity-price entity.
- Vehicle-specific and Home Assistant zone-based charging tariff configuration.
- Additional route export functionality.

### Improved
- Persisted charging costs to avoid recalculation using a later tariff value.
- Tariff migration and configuration handling.

### Fixed
- Handling of malformed legacy JSON in stored route data.

### Testing and limitations
- Dynamic tariff calculation and persistence tested with simulated price data.
- A full charging session with a live dynamic tariff provider has not yet been validated.
- Optional EV-versus-combustion cost comparison (issue #70) is not included.
- Back up `ford_triplog.db` and Home Assistant configuration before upgrading.


## 2.6.0

### Added

- Added a vehicle-scoped operating-cost/TCO module for financing, insurance, road tax, maintenance/repairs, tolls/vignettes and other vehicle expenses.
- Added SQLite tables and a canonical monthly TCO view for economic cost allocation per `vehicle_id`.
- Added shared TCO sensors for financing, insurance, road tax, individual cost history and the combined vehicle cost overview.
- Added monthly and yearly TCO summaries including fixed costs, variable costs, total costs, driven distance and cost per kilometre.
- Added leasing/financing contract management with local document storage, PDF text extraction and optional OCR fallback.
- Added insurance-policy management with policy metadata, payment information and optional document-assisted extraction.
- Added vehicle road-tax management with validity periods and monthly TCO allocation.
- Added maintenance, repair, tyre/wear, care/accessory, vignette/toll and other expense records with optional PDF/image receipts.
- Added vehicle master-data storage for VIN, registration number, make/model, first registration, type approval, power and vehicle weights.
- Added vehicle-document management and registration-document assisted import from PDF/image files.
- Added warranty tracking for the vehicle, EV components and high-voltage battery with time and mileage limits.
- Added SQLite-backed vehicle ConfigEntry recovery snapshots and a setup flow for restoring an unclaimed stored vehicle configuration.
- Added explicit `start_latitude`, `start_longitude`, `end_latitude`, `end_longitude`, `center_latitude` and `center_longitude` attributes to Last Route and Route History.

### Improved

- Vehicle cost reporting reuses the existing effective charging-session costs instead of calculating charging costs a second time; billed/receipt-derived values remain authoritative.
- Recurring and validity-based costs are allocated to the economic period they cover instead of to the date an invoice happens to be paid.
- Leasing first/special payments are smoothed across the contract term for TCO; residual value is retained as contract information and is not automatically counted as a running cost.
- Insurance TCO uses the policy premium as the economic basis while payment cadence/amount remains descriptive cash-flow information.
- Last Route and Route History now expose their normal Home Assistant `latitude` / `longitude` at the first displayed route coordinate so map cards can open at the route start.
- The previous route geometric centre remains available explicitly as `center_latitude` / `center_longitude`.
- Vehicle details combine stored master data with the live odometer and calculated warranty remainder where available.
- Stored configuration snapshots protect otherwise unclaimed vehicle records from orphan cleanup so a missing ConfigEntry can be reconstructed without losing history.
- The German last-trip SOC recovery display name was standardized to **Rekuperation der letzten Fahrt**; English and Polish translations were aligned while keeping entity identity stable.

### Fixed

- Fixed route cards opening around a geometric centre when the more useful default focus is the beginning of the route.
- Fixed the recovery gap where restoring only `ford_triplog.db` preserved vehicle history but not enough Home Assistant source mapping to recreate the vehicle ConfigEntry.

### Notes

- Direct upgrade from Ford Triplog 2.5 is supported; no manual SQLite conversion is required.
- New cost, document, warranty and recovery tables/views are created automatically during normal database initialization.
- The Home Assistant ConfigEntry remains the active runtime configuration. SQLite configuration snapshots are recovery templates, not a second live configuration source.
- Global home charging tariffs remain shared SQLite master data and are intentionally not duplicated into per-vehicle recovery snapshots.
- Automatically discovered Ford physical plug-state entities remain runtime-only and are rediscovered after recovery.
- Final public release build: **26055**.

## 2.5.0

### Added

- Added production multi-vehicle support with stable internal `vehicle_id` values and vehicle-scoped SQLite data.
- Added vehicle identity discovery from Home Assistant registries, including VIN, display name, manufacturer, model and source where available.
- Added a shared vehicle selector so the existing Ford Triplog dashboard/history entities can switch between loaded vehicles without duplicating the complete entity set.
- Added vehicle-aware configuration/options flows and vehicle-specific manual actions.
- Added global SQLite-backed home charging tariff storage shared safely across multiple vehicle ConfigEntries.
- Added optional automatic Ford EV plug-state discovery for compatible Ford Connect/FordPass devices.

### Improved

- Existing SQLite data is migrated into the multi-vehicle schema and assigned to the original vehicle without requiring a manual database conversion.
- Trips, charging sessions, Journeys, Routes, current/last caches, receipts, metadata, charging sites and statistics are isolated by vehicle where applicable.
- Shared History and dashboard entities follow the selected vehicle context while preserving the established entity IDs.
- Ford charging sessions can remain open across `IN_PROGRESS -> COMPLETED/READY -> IN_PROGRESS` transitions while the physical plug remains connected.
- An explicit physical plug disconnect closes the Ford charging session; unavailable/unsupported plug states retain the last valid physical state instead of creating false transitions.
- Vehicle sources without a supported physical plug-state entity continue to use the established charging-state lifecycle.
- Route Tracker source consistency is checked against vehicle GPS before the final route is accepted.
- When the auxiliary phone/device tracker and vehicle GPS disagree by more than 250 m at Trip end, vehicle GPS becomes authoritative and auxiliary route points are discarded.
- If an auxiliary tracker incorrectly replaced a provisional Trip start, the original vehicle start position is restored when a source mismatch is detected.
- Home charging tariff periods are stored once globally in SQLite instead of being duplicated across vehicle ConfigEntries.

### Fixed

- Fixed Ford charging sessions being split when preconditioning or another later transfer segment resumed charging without the vehicle being unplugged.
- Fixed phantom routes when a configured phone/device tracker was not travelling with the vehicle, for example while the vehicle was being moved in a workshop.
- Fixed implausible Route Tracker points being retained in the completed stored route after a large vehicle/auxiliary-GPS mismatch.
- Fixed stale provisional Trip start coordinates remaining authoritative after the Route Tracker source was later proven to belong somewhere else.

### Notes

- Ford Connect remains the recommended source for Ford vehicles; compatible FordPass entities can still be used where available.
- Multi-vehicle support is source-agnostic at the entity layer. A compatible non-Ford source can be used when it exposes the required Home Assistant entities; such sources do not automatically receive Ford-specific plug-state handling.
- Release testing covered multiple vehicles, normal and dense GPS routes, Smart Trip handling, charging-session resume while still plugged in, and a workshop scenario with the auxiliary phone tracker roughly 27 km away from the vehicle.
- No manual SQLite conversion is required when upgrading from 2.4.
- Final public release: Build 25023.

## 2.4.0

### Added

- Added SOC-based net recuperation fields for Trips: `soc_recovered` and `regenerated_energy_kwh`.
- Added recuperation statistics including recovered SOC, net recuperated energy, recuperation-trip count, average recuperation and top recuperation Trip.
- Added monthly driving statistics with distance, Trip/Journey counts, driving time, net battery energy, average consumption and recuperation.
- Added monthly driving-statistics CSV export.
- Added monthly charging statistics split into Home, Work and External charging, including energy, cost and session counts.
- Added rolling monthly charging history, yearly summaries and monthly charging-statistics CSV export.
- Added user-defined places for automatic Journey pause assignment, including name, category, description, coordinates, radius and optional icon.
- Added direct creation of user-defined places from existing Journey pauses.
- Added duplicate protection for near-identical user-defined places.
- Added vehicle-source health monitoring with `healthy`, `degraded`, `grace_period`, `unavailable` and `unknown` states.
- Added a vehicle-source connectivity binary sensor and a translated dashboard status sensor with dynamic icons.
- Added one Home Assistant Persistent Notification per continuous vehicle-source outage after a 20-minute grace period.

### Improved

- Improved AC/DC charging start handling using the reported charging type.
- Added delayed Start-SOC stabilization to reduce incorrect SOC jumps at charging start.
- Preserved the last valid live charging snapshot when Ford clears charging attributes immediately after a manual stop.
- Charging completion now captures available end-SOC, charging type and charger-energy values before unplugging.
- Charging energy sources are retained separately instead of silently overwriting one another.
- Ford Last Charge remains the final reconciliation source when matching session data becomes available later.
- Billed receipt energy has highest priority for charging-cost calculations.
- Known-place display priority is Home Assistant zone → user-defined place → existing location/address.
- Manual pause edits retain priority over automatically assigned place data.
- Full Journey rebuild now runs as a Home Assistant background task.
- Added a central non-queuing guard so only one Journey maintenance operation can run at a time.
- Historical near-duplicate Trips are filtered deterministically during full Journey rebuild.
- Added maintenance-only tolerance for short historical Trip/charging timestamp overlaps when their locations match.
- Vehicle-source recovery resets the outage notification state so a later independent outage can notify again.
- Startup logging includes the Ford Triplog version and build number.

### Fixed

- Fixed repeated/queued Journey rebuild requests deleting newly rebuilt Journeys and starting again.
- Fixed historical Trips remaining unassigned because of short charging/Trip timestamp overlaps.
- Fixed date-filtered CSV exports when Home Assistant provides date values as strings.
- Corrected Home Assistant state metadata for recuperation and monthly charging sensors.
- Fixed duplicate historical Trip records influencing Journey rebuild results by filtering near-identical duplicates before processing.
- Fixed multi-day Journeys being assigned completely to the Journey start date in Daily History and Top Day.
- Daily Journey/Top Day aggregation now assigns individual Journey items to their local calendar day while preserving the original multi-day Journey.
- History date selection now includes follow-up days that exist only through items of a multi-day Journey.
- Fixed overnight gaps of a multi-day Journey being counted as duration of the first calendar day.

### Notes

- Normal live Journey matching remains strict; the additional timestamp-overlap tolerance is used only during maintenance rebuilds.
- Ford Last Charge is intentionally excluded from live vehicle-source outage detection.
- A complete source outage is declared only when all monitored live vehicle entities remain unavailable for 20 minutes.
- EVCC is not used as a fallback vehicle-data source in 2.4.
- Final public release: Build 24405.

## 2.3.0

### Added

-   SQLite is now the sole productive Ford Triplog storage backend.
-   Added one-time legacy JSON import paths with persistent migration
    markers so already migrated legacy data is not scanned again on every
    Home Assistant restart.
-   Added direct Home Assistant `device_tracker` support as a Route
    Tracker GPS source.
-   Added active-route SQLite snapshots while a trip is running. Dense
    route data is persisted at most once per 60 seconds and is force-saved
    on trip start, Smart Trip pause/resume, shutdown and trip completion.
-   Added Route maintenance actions for rebuilding the latest route,
    raw/failed routes or all stored routes through the configured OSRM
    server.
-   Added OSRM chunked map matching for dense GPS traces that exceed the
    common OSRM limit of 100 trace coordinates per request.
-   Added service metadata for `ford_triplog.rebuild_last_route`.

### Improved

-   Trip-end GPS selection now compares the latest valid point from the
    configured Route Tracker source with the vehicle tracker and uses the
    point with the newest timestamp after the Smart Trip timeout.
-   Home Assistant Companion App high-accuracy `device_tracker` data can
    be recorded directly without going through the slower Geocoded
    Location sensor.
-   OSRM matching now processes long traces in overlapping chunks while
    preserving the original raw GPS points.
-   OSRM requests use `tidy=false` so returned tracepoints stay aligned
    with the submitted GPS points and matching diagnostics remain
    meaningful.
-   The Last Route sensor now follows the latest completed stored route
    and refreshes safely through Home Assistant's event loop.
-   The public **Last Tour** view now represents the latest completed
    individual Trip rather than a complete Journey/day aggregation.
-   Route rebuilds preserve the original raw trace and replace matched
    route geometry only after a successful plausibility check.
-   Source selectors now prevent Ford Triplog's own entities from being
    selected as vehicle or Route Tracker input sources.
-   Charging-session recovery now handles stale/current charging records
    more robustly during startup and can reconcile delayed Ford Last Charge
    data after the session has already been archived.
-   Matching Last Charge data can repair archived charging sessions with
    the exact Ford `plugInTime`, `plugOutTime`, start/end SOC and available
    session energy data.
-   Journey rebuilding and History sensors refresh more reliably after
    completed trips, charging sessions and charging-cost changes.
-   Charging History now refreshes directly when stored charging data is
    updated.
-   Receipt/OCR retry handling and OCR-derived charging-cost metadata were
    improved.
-   Numeric vehicle states are normalized consistently, including
    `unknown` and `unavailable` values.
-   Trip energy calculations now use the configured usable battery
    capacity instead of a fixed battery value.
-   Charging and ignition transition handling now ignores temporary
    `unknown`, `unavailable`, `Unsupported` and missing source states instead
    of interpreting them as real start/stop transitions.
-   Completed charging sessions can be corrected later when delayed Ford
    Last Charge data becomes available after the local session was already
    archived.
-   Electroverse receipt parsing now supports current German and English
    receipt layouts, including provider, charging location, start/end time,
    billed energy, gross session cost and applied credit.
-   Trip and lifetime consumption statistics now use the signed net battery
    energy derived from SOC change so Trips with net recuperation reduce the
    calculated energy balance instead of being clipped to zero.
-   Zero-distance Trips no longer contribute energy to distance-based
    consumption statistics.
-   The usable battery-capacity default is centralized at 77 kWh and is
    written explicitly for new installations; existing configured values
    remain unchanged.
-   English configuration strings were completed to match the German and
    Polish translation coverage.
-   Remaining filesystem work and entity listener handling were aligned
    with current Home Assistant event-loop and lifecycle requirements.
-   Removed remaining normal-runtime dependency on parallel JSON/SQLite
    production storage.

### Fixed

-   Fixed duplicate Trip start/end processing caused by closely spaced
    vehicle state changes.
-   Fixed stale or early route endpoints when the vehicle tracker received
    a newer GPS fix after ignition-off.
-   Fixed OSRM `TooBig` failures for dense Route Tracker traces with more
    than 100 GPS points.
-   Fixed false OSRM rejection caused by `tidy=true` changing the
    tracepoint/input alignment.
-   Fixed thread-unsafe Last Route, Charging History and Top Charging
    refresh scheduling.
-   Fixed OCR handling when a synchronous parser raised an exception.
-   Fixed delayed Last Charge publication not updating the matching
    archived charging session.
-   Fixed Journey loss caused by small timestamp overlaps between the end
    of a charging session and the following Trip by using exact charging
    timestamps where available and a small reconciliation tolerance.
-   Fixed Trip finalization failures when SOC or odometer entities were
    temporarily `unavailable`.
-   Fixed the Build 23039 runtime regression where Last Charge
    reconciliation still referenced the removed `Charge._optional_float()`
    helper. Build 23040 uses the shared numeric normalization helper
    consistently.
-   Fixed repeated legacy migration scans after successful SQLite
    migration.
-   Fixed configuration paths that could allow Ford Triplog output
    entities to be selected as their own input source.
-   Fixed binary-sensor listener cleanup and coordinator-based availability
    handling.
-   Fixed sensor documentation that listed entities not provided by Ford
    Triplog.
-   Fixed temporary Ford Connect outages fragmenting charging sessions or
    producing false charging/ignition transitions.
-   Fixed delayed Last Charge data not correcting an already archived
    charging session after the reconciliation timeout.
-   Fixed Electroverse receipts being matched by a generic MOVE profile or
    returning missing charging location/start/end values.
-   Fixed Electroverse receipt costs so the gross charging-session amount is
    used while applied credit remains separate.
-   Fixed average consumption being overstated because Trips with net SOC
    gain from recuperation were previously stored as 0 kWh instead of
    negative net battery energy.
-   Fixed distance-based consumption statistics being distorted by
    zero-distance Trips carrying energy values.

### Cleanup

-   Removed obsolete `trip_energy.py`; Trip energy uses the configured
    battery capacity directly.
-   Removed the obsolete component-side `build_charging_database.py`; the
    maintained charging-database build workflow remains in `tools/`.
-   Replaced the external `async_timeout` usage with Python's built-in
    `asyncio.timeout()`.

### Vehicle Data Sources

-   Ford Triplog remains entity-based and can use compatible Ford vehicle
    entities supplied by Home Assistant integrations.
-   Ford Connect is the recommended vehicle data source for Ford Triplog
    2.3.
-   FordPass remains usable where available, but it is an unofficial
    integration and was temporarily affected by Ford backend changes in
    late August 2026.

### Storage Notes

-   Existing JSON data remains usable as a migration/import source and
    backup, but it is no longer maintained as a parallel production
    datastore.
-   Receipts remain stored as files and their metadata remains linked
    through Ford Triplog storage.
-   Raw GPS route points remain preserved independently from OSRM-matched
    route geometry.
-   Ford Triplog 2.3.0 final is released as Build 23048.

## 2.2.0

### Added

-   Added CSV export for stored Trips, Journeys and charging sessions.
-   Added direct CSV download through the Home Assistant options flow so
    exported files do not need to be retrieved manually from the Home
    Assistant filesystem.
-   Added configurable vehicle data-source entities in Ford Triplog
    settings, allowing the tracked Ford entities to be changed without
    reinstalling the integration.
-   Added a guarded workflow for deleting clearly invalid charging
    sessions, such as zero-energy or otherwise implausible sessions.
-   Added pause-specific receipt management with direct receipt upload,
    listing, opening and deletion.
-   Added pause receipts to Journey History sensor attributes with signed
    receipt URLs for dashboard access.

### Improved

-   Journey History now includes pause titles, notes, costs and receipt
    data for the selected History date.
-   Pause management keeps the newest pauses first.
-   Pause receipt views now show pause-specific context instead of
    charging-only fields.
-   Multiple receipts can be linked to one pause and displayed together
    in dashboards.
-   Invalid charging-session deletion rebuilds dependent Journey and
    statistics data and refreshes the stored last charging session when
    required.
-   Existing receipt files are preserved when an invalid charging
    session is deleted.
-   Export and deletion dialogs were cleaned up and synchronized across
    German, English and Polish translations.

### Fixed

-   Fixed Journey History date-selection and display issues affecting
    archived Journey data.
-   Fixed thread-unsafe refresh scheduling in the History date selector.
-   Fixed charging-session deletion compatibility with stored Charge
    objects and the SQLite backend.
-   Fixed missing charging-session delete formatting and translation
    handlers in the options flow.
-   Fixed translation placeholder validation for charging-site database
    import.
-   Fixed pause receipt detail navigation and delete-action handling.

## 2.1.1

### Fixed

-   Fixed the shared **History Date** selector not refreshing when new
    Journey or charging history becomes available while Home Assistant
    is running.
-   New History dates now appear without requiring a Home Assistant
    restart or integration reload.

### Improved

-   Pause management now lists the newest pauses first.
-   Updated the Journey History dashboard example to display pause
    titles, notes and costs.

## 2.1.0

### Added

-   Local SQLite storage backend alongside the existing JSON storage.
-   Configurable JSON or SQLite read backend, with JSON remaining the
    default after upgrade.
-   SQLite storage and reads for Trips, charging sessions, Journeys,
    Routes, caches, charging and pause metadata, receipts, user receipt
    parser profiles, charging locations, statistics and diagnostics.
-   SQL-backed support for Top Trip, Top Journey, Top Day, Top Charging,
    Top Departures & Destinations and Top Routes.

### Improved

-   Journey rebuild now loads Trips and charging sessions from the
    selected storage backend.
-   Statistics are recalculated during setup/reload from the selected
    backend.
-   Added incremental startup mirroring and comparison to avoid
    unnecessary SQLite writes.
-   Added runtime guards and locking for SQLite schema initialization
    and metadata migration.
-   Cached user-defined charging locations and reduced repeated
    metadata/database reads.
-   Added bulk Route lookups and reduced redundant Top Statistics and
    Route History database access.
-   Coalesced rapid coordinator update bursts and disabled redundant
    polling for push-driven sensors.
-   Preserved JSON fallback behavior throughout the 2.1 migration.

### Fixed

-   Fixed manual charging-cost editing when additional costs such as
    parking fees are set to `0`.
-   Improved charging-cost recalculation consistency for stored home
    charging sessions.
-   Fixed Journey rebuild returning zero source records in SQLite-only
    mode.
-   Fixed statistics depending on the number of remaining JSON archive
    files.
-   Added automatic statistics refresh after setup/reload.

## 2.0.0

### Added

-   Route Tracker for recording the driven route independently from the
    normal Ford vehicle tracker
-   Support for ABRP latitude/longitude entities as a Route Tracker
    position source
-   Support for Home Assistant Companion App Geocoded Location as a
    Route Tracker position source
-   Persistent route storage linked to the corresponding Trip ID
-   Automatic route recovery after Home Assistant or integration restart
-   Smart Trip pause and resume support for route recording
-   Trip start and end GPS points as authoritative route endpoints
-   Native Last Route sensor with GeoJSON route data
-   Optional local OSRM integration for road-based route matching
-   Configurable OSRM server URL and matching radius
-   Automatic OSRM matching when a route is finalized
-   Raw GPS points are always preserved independently from the matched
    route
-   `ford_triplog.rebuild_last_route` service to rebuild the latest
    route using the configured OSRM server
-   Route matching diagnostics including raw/matched point counts, route
    distance, confidence and unmatched tracepoints

### Improved

-   ABRP latitude and longitude synchronization using debounce handling
-   Protection against mismatched latitude/longitude update timestamps
-   Protection against stale GPS coordinates at trip start and trip end
-   Route recording survives Smart Trip pauses without losing previously
    collected points
-   Active and paused routes are persisted continuously instead of only
    when a trip ends
-   Route storage remains independent from Trip and Journey storage
-   Local-first route processing with no external routing service
    required when using a local OSRM instance

### Notes

-   Route Tracker is optional and does not replace the existing Ford
    Triplog vehicle tracker.
-   OSRM route matching is optional. Raw GPS route recording works
    without OSRM.
-   A local OSRM server is recommended for regular route matching.
-   OSRM preprocessing can require substantial memory for large map
    regions. Building large datasets on a PC/server and running the
    finished dataset on a smaller Docker host is recommended.

## 1.9.2

### Fixed

-   Fixed a race condition that could create duplicate Journey files
    during automatic Journey rebuilds.
-   Reduced the size of the **Last Journey Overview** sensor attributes
    to stay below the Home Assistant Recorder attribute limit and
    prevent recorder warnings.

### Improved

-   Added a helpful note to the receipt viewer explaining a Home
    Assistant browser limitation when opening receipts. If direct
    opening does not work, users can open the receipt via **Open link in
    new tab**.

------------------------------------------------------------------------

## 1.9.1

### Added

-   Manual import of pre-generated OpenStreetMap charging-site
    databases.
-   Official GitHub charging-site database repository for supported
    countries.

### Improved

-   Improved charging-site database management.
-   Extended translations and documentation.
-   Added fallback workflow when automatic OpenStreetMap downloads are
    not possible.

------------------------------------------------------------------------

## 1.9.0

### Added

-   Pause management with editable categories, titles, notes and
    locations.
-   Receipt management for charging sessions and pauses.
-   OCR integration for automatic receipt processing.
-   Receipt parser profiles.
-   Charging receipt management within the charging session workflow.
-   Manual charging cost management with detailed cost breakdown.
-   User-defined charging locations.

### Improved

-   Charging workflow.
-   Options flow.
-   Journey timeline.
-   Charging cost calculation.
-   Local storage and metadata handling.

------------------------------------------------------------------------

## 1.8.0

### Added

-   Complete Journey energy balance.
-   Journey battery statistics.
-   Automatic home charging cost calculation.
-   Seasonal home electricity tariffs.
-   Journey charging cost statistics.
-   Extended Journey dashboard sensors.

### Improved

-   Journey calculations.
-   Energy calculations.
-   Charging statistics.
-   Dashboard support.

------------------------------------------------------------------------

## 1.7.0

### Added

-   Automatic Journey rebuild after completed trips.
-   Journey timeline with local timestamps.
-   Charging and pause locations.
-   Journey maintenance tools.
-   Extended dashboard examples.

### Improved

-   Journey generation.
-   Timeline formatting.
-   GPS location handling.
-   Translation coverage.

### Fixed

-   UTC time display in Journey timeline.
-   Journey rebuild reliability.
-   GPS freshness handling.
-   Various Journey stability improvements.

------------------------------------------------------------------------

## 1.6.0

### Added

-   Journey management.
-   Journey update, rebuild and delete.
-   Journey history and native Journey sensor.
-   OpenStreetMap charging-site database download and import.
-   User-defined charging locations.
-   Intelligent charging-site recognition.
-   Configurable Journey home zone, timeout and maximum gap.
-   Polish translations.

### Improved

-   Trip detection.
-   Charging detection.
-   Multi-trip and multi-charge Journey handling.
-   Configuration flow.
-   Options flow.
-   Translation coverage.
-   Diagnostics and local storage.

### Fixed

-   Multi-day Journey handling.
-   Home detection reliability.
-   Journey rebuild behaviour.
-   Translation validation.
-   Various stability and reliability improvements.
