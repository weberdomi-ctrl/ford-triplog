# Ford Triplog Roadmap

This roadmap summarizes completed Ford Triplog releases and the next planned development areas.

---

# Version 2.0.x

## Version 2.0.3 – Maintenance and Statistics

Ford Triplog 2.0.3 focuses on technical cleanup, statistics and location resolution:

- Use English consistently as the internal base language and translation fallback
- Consolidate translation keys and entity naming
- Top Departures & Destinations
- Top Routes
- Home Assistant zone-aware location statistics
- User-defined charging-location lookup for trip statistics
- OpenStreetMap charging-location lookup for trip statistics
- 50 m GPS clustering where no known location is available
- Address fallback where no better location can be resolved
- Recorder and Route History cleanup
- Additional dashboard examples and statistics
- General code cleanup after the 2.0.x feature expansion

Location statistics use the following resolution priority:

1. Home Assistant zone
2. User-defined Ford Triplog charging location
3. Known OpenStreetMap charging location
4. 50 m GPS cluster
5. Stored address fallback

---

# Version 2.1 – SQLite Storage Migration

Version 2.1 implements the first production-capable SQLite storage backend while keeping JSON available as a compatibility and fallback path.

## Implemented – Database Mirror

- Local SQLite database
- Existing JSON data mirrored/migrated into corresponding database tables
- Parallel JSON and SQLite writes for the transition period
- Existing IDs and record structures preserved where possible
- Non-destructive migration behavior
- JSON remains available for compatibility and recovery

## Implemented – Selectable Read Backend

- Selectable JSON or SQLite read backend
- JSON remains the default after upgrade
- SQLite must be enabled explicitly by the user
- Backend selection persists in Home Assistant options
- Integration reloads when storage options change
- Statistics are recalculated from the selected backend after setup/reload

## Implemented – SQLite-backed Data

SQLite-backed reads are available for:

- Trips
- Charges
- Journeys
- Routes
- Current and last caches
- User-defined charging locations
- Pending charging locations
- Charging metadata
- Pause metadata
- Receipts and OCR/parser state
- User-created receipt parser profiles
- Statistics and diagnostics

Bundled receipt parser profiles remain program data and are not migrated into user storage.

## Implemented – Backend-independent Maintenance

- Journey rebuild reads Trips and Charges from the selected backend
- Journey rebuild no longer depends on archived JSON file paths in SQLite mode
- Statistics read their source archives from the selected backend
- Derived statistics are refreshed after integration setup/reload
- JSON and SQLite can therefore be compared without carrying statistics from the previously selected backend

## Implemented – SQL Queries and Views

SQLite views and queries are used where they provide a clear benefit, including support for:

- Top Trip
- Top Journey
- Top Day
- Top Charging
- Top locations
- Top routes

Application-specific logic such as Home Assistant zone resolution, charging-site matching and GPS clustering remains in Python.

## Implemented – Runtime and Startup Optimization

- Incremental startup mirroring for Trips and Charges
- Incremental startup mirroring for Journeys and Routes
- Existing identical records are skipped instead of being rewritten to SQLite
- SQLite-only archive records are preserved during compatibility mirroring
- Bulk mirror-index reads for Journey and Route comparison
- Combined main-storage snapshot for efficient Trip, Charge and cache comparison
- SQLite schema initialization runs only once per Home Assistant runtime
- Parallel database initialization is protected by an asynchronous lock
- Metadata and legacy migration checks are guarded against repeated execution
- User-defined charging locations are cached after initial loading
- Bulk Route reads are used for multiple Trip IDs
- Top Locations and Top Routes share cached location resolution data
- Rapid coordinator update bursts are coalesced before sensor publication
- Redundant periodic polling is disabled for push-driven Ford Triplog sensors

## Transition Policy

SQLite is available as an explicit read option in 2.1, but JSON remains the default for upgraded installations.

This allows the SQLite backend to be tested under normal use without silently changing storage behavior for existing users.

Version 2.2 continues the parallel JSON/SQLite transition so the SQLite backend can gain further real-world testing before the final storage cutover.

---

# Version 2.2 – Reliability, Export & Maintenance

Version 2.2 completes the next practical feature layer on top of the
2.1 parallel JSON/SQLite storage architecture.

## Implemented – CSV Export

Ford Triplog now provides CSV export for:

- Trips
- Journeys
- Charging sessions

Exports support optional date ranges and can be downloaded directly
through the Home Assistant options flow.

The export format uses practical flattened columns instead of exposing
internal JSON payloads directly.

## Implemented – Configurable Vehicle Data Sources

- Vehicle data-source entities can be changed from Ford Triplog settings
- Existing stored Triplog data is preserved
- The integration can be pointed to different compatible Ford entities
  without reinstalling Ford Triplog

## Implemented – Invalid Charging Session Cleanup

- Suspicious charging sessions are filtered before deletion is offered
- Explicit confirmation is required
- Dependent Journeys and statistics are rebuilt after deletion
- The stored last charging session is refreshed when required
- Existing receipt files are preserved

## Implemented – Pause Receipt Workflow

- Direct receipt upload from a selected pause
- Multiple receipts per pause
- Optional receipt notes
- Open and delete pause receipts
- Pause-specific receipt detail views
- Pause receipts exposed in Journey History with signed dashboard URLs
- Dedicated dashboard cards can display pause duration, location, costs
  and all receipts linked to the pause
- OCR is not required for pause receipts

## Implemented – History Reliability

- Fixed Journey History date-selection/display issues
- Newest pauses are shown first
- Pause titles, notes and costs are exposed in Journey History
- History selector refresh scheduling follows Home Assistant thread-safety
  requirements
- Pause receipts follow the shared selected History date

## Storage Policy for 2.2

- JSON and SQLite continue to be written in parallel
- The selectable read backend remains available
- SQLite continues to receive real-world validation
- No write-backend selector is planned
- Storage architecture remains compatible with 2.1 throughout this release

---

# Version 2.3 – SQLite Primary Storage & Route Reliability

Version 2.3 completes the storage migration started in 2.1 and expands
the Route Tracker for dense Home Assistant Companion App GPS data.

Status: **Released**

## Implemented – SQLite-only Production Storage

- SQLite is the sole productive Ford Triplog storage backend
- Parallel JSON production writes are removed
- Existing JSON data remains available as a migration/import source
- Persistent migration markers prevent already completed legacy imports
  from being scanned again after every Home Assistant restart
- Runtime complexity from maintaining two synchronized production
  formats is removed
- Receipts remain stored as files and linked through persistent metadata

## Implemented – Safer Source Configuration

- Vehicle source entities remain configurable
- Ford Triplog's own output entities cannot be selected as their own
  source
- Route Tracker source selection uses the same self-reference protection
- Obsolete configuration paths were removed during the 2.3 cleanup

## Implemented – Home Assistant Device Tracker Route Source

Route Tracker position sources now include:

- ABRP latitude/longitude sensors
- Home Assistant Companion App Geocoded Location
- Direct Home Assistant `device_tracker` GPS

The direct tracker source reads latitude/longitude from the entity
attributes and uses the Home Assistant update timestamp.

This enables dense high-accuracy Companion App traces without depending
on the slower Geocoded Location sensor.

## Implemented – Trip-end GPS Selection

At Smart Trip timeout Ford Triplog compares the newest valid point from:

- the configured Route Tracker source
- the configured vehicle tracker

The point with the newest timestamp is used as the authoritative route
endpoint.

This prevents an older route-source point from winning merely because it
is geographically close to an earlier ignition-off snapshot.

## Implemented – Dense OSRM Map Matching

- Long traces are split into chunks below the common OSRM 100-coordinate
  matching limit
- Chunks overlap to preserve continuity
- Matched chunk geometries are merged into one route
- OSRM matching uses `tidy=false` to keep tracepoints aligned with the
  submitted GPS points
- Raw GPS points are always retained independently
- Match diagnostics include raw/matched counts, unmatched tracepoints,
  distance and confidence

## Implemented – Route Maintenance

Stored routes can be reprocessed through the configured OSRM server.

Maintenance modes include:

- latest route
- raw/failed routes
- all routes

Existing raw data is preserved and matched geometry is replaced only
after a successful plausibility check.

## Implemented – Last Tour / Last Route Reliability

- Last Tour represents the latest completed individual Trip
- Last Route resolves the latest completed stored route
- Last Route refresh scheduling follows Home Assistant thread-safety
  requirements
- Route map entities continue to expose a separate map-centre coordinate
  and GeoJSON geometry

---

# Version 2.4 – Charging Reliability, Statistics, Journey Places & Source Health

Status: **Released**

Version 2.4 consolidates charging-data reliability improvements, new energy/statistics reporting, reusable Journey places, safer historical Journey maintenance and vehicle-source health monitoring.

## Implemented – Charging Source Reconciliation

- AC/DC charging type handling
- Delayed Start-SOC stabilization
- Live charging snapshots for SOC, charging type and charger energy
- Preservation of the last valid live snapshot when Ford clears values after a manual stop
- Completion snapshot for available end-SOC, charging type and charger energy
- Separate storage of technical charging-energy sources
- Ford Last Charge reconciliation for already completed sessions
- Billed receipt energy has highest priority for charging-cost calculations
- Improved charging-energy provenance and session transparency

## Implemented – Recuperation and Monthly Driving Statistics

- Trip fields `soc_recovered` and `regenerated_energy_kwh`
- SOC-based net recuperation statistics
- Total recovered SOC
- Total net recuperated energy
- Recuperation-trip count
- Average recuperation
- Top recuperation Trip
- Monthly driving distance
- Monthly Trip and Journey counts
- Monthly driving time
- Monthly net battery energy
- Monthly average consumption
- Monthly recuperation values
- Monthly driving-statistics CSV export

## Implemented – Monthly Charging Statistics

- Home / Work / External classification
- Energy, cost and session count per category
- Current-month totals
- Rolling monthly history
- Yearly summaries
- Monthly charging-statistics CSV export
- Energy-source selection aligned with stored charging-session provenance

## Implemented – User-defined Places

- Reusable places for automatic Journey pause assignment
- Name, category and description
- Latitude / longitude and configurable radius
- Optional MDI icon
- Direct creation from an existing Journey pause
- Duplicate protection for near-identical places
- Home Assistant zone → user-defined place → existing location/address display priority
- Manual pause edits retain priority

## Implemented – Journey Maintenance Reliability

- Full rebuild runs as a Home Assistant background task
- Central non-queuing maintenance guard
- Duplicate/queued rebuild requests are rejected
- Deterministic filtering of near-identical historical duplicate Trips
- Maintenance-only reconciliation of short historical Trip/charging timestamp overlaps when locations match
- Normal live Journey matching remains unchanged

## Implemented – Vehicle-source Health Monitoring

- Health states: healthy, degraded, grace period, unavailable and unknown
- Connectivity binary sensor
- Translated dashboard/badge status sensor
- Dynamic health-state icons
- 20-minute grace period before declaring a complete source outage
- One Home Assistant Persistent Notification per continuous outage
- Recovery resets the notification state
- Ford Last Charge excluded from live-source outage detection

## Deferred beyond 2.4

The following earlier 2.4 ideas were not required for the final 2.4 release and remain candidates for future development:

- Route export for third-party applications
- Raw GPS export with timestamps
- GPX / GeoJSON route export
- Optional enriched GPS point metadata such as altitude, accuracy, speed and course
- Further charging metadata presentation improvements

---

# Version 2.5 – Multi-Vehicle, Charging Session & Route Source Reliability

Status: **Released**

Version 2.5 turns the existing single-vehicle runtime into a production
multi-vehicle architecture while keeping the established local-first SQLite
storage and shared Home Assistant dashboard model.

## Implemented – Multi-Vehicle Storage and Runtime

- Stable internal `vehicle_id` per configured vehicle
- Vehicle registry with VIN, display name, manufacturer, model and source metadata where available
- Vehicle-scoped Trips, charging sessions, Journeys and Routes
- Vehicle-scoped current/last caches and operational metadata
- Existing pre-2.5 SQLite rows migrated non-destructively to vehicle 1 / the original vehicle context
- One shared SQLite database remains the sole productive datastore
- Shared Ford Triplog entity set follows the selected vehicle context instead of duplicating the complete dashboard per ConfigEntry
- Vehicle selector synchronizes dashboard/history context and options-flow vehicle selection

## Implemented – Vehicle-aware Configuration

- Vehicle identity discovery from Home Assistant registries
- VIN-based duplicate protection where a stable VIN is available
- Vehicle-specific options and manual maintenance context
- Compatible entity-based non-Ford sources can use the common Triplog lifecycle
- Ford-specific capabilities remain capability-gated to supported Ford sources

## Implemented – Physical Plug-aware Ford Charging

- Optional Ford EV plug-state entity is auto-detected on the same Home Assistant device
- `IN_PROGRESS -> COMPLETED/READY -> IN_PROGRESS` can remain one physical session while the plug stays connected
- Explicit unplug/disconnect closes the physical session
- Temporary unknown/unavailable plug states retain the last valid physical state
- Resumed transfer energy can be accumulated into the same stored charge
- Sources without supported physical plug state retain the established charging-state lifecycle

## Implemented – Route Tracker Source Guard

- Auxiliary Route Tracker GPS is compared with vehicle GPS at Trip completion
- Vehicle GPS is authoritative when the sources differ by more than 250 m
- Detached phone/device-tracker points are discarded from the completed route
- Original vehicle start coordinates are restored if a provisional start was previously replaced by an invalid auxiliary tracker
- Normal dense Route Tracker and OSRM behavior remains unchanged when both sources are geographically consistent

## Implemented – Shared Home Charging Tariffs

- Home charging tariff periods are stored globally in SQLite
- Multiple vehicle ConfigEntries use the same tariff definition
- Existing ConfigEntry tariff data is migrated once and deduplicated

---

# Version 2.6 – Vehicle Costs, Documents, Recovery & Reporting

Status: **Released**

Version 2.6 builds on the multi-vehicle foundation from 2.5 and adds a local per-vehicle cost/TCO layer, vehicle master data/documents, warranty tracking, richer route-map metadata and ConfigEntry recovery snapshots.

## Implemented – Vehicle Cost/TCO Module

- Vehicle-scoped financing/leasing contracts
- Vehicle-scoped insurance policies
- Vehicle-scoped road-tax periods
- Maintenance, repair, tyre/wear, care/accessory, toll/vignette and other expense records
- Optional PDF/image receipts and supporting documents
- Canonical SQLite monthly cost view
- Monthly fixed/variable/total cost reporting
- Rolling monthly TCO breakdown
- Yearly summaries
- Total and fixed cost per kilometre using existing driving statistics
- Effective charging costs reused from existing charging statistics
- No cost/km division when driven distance is zero

## Implemented – Economic Cost Allocation

- Leasing first/special payments are smoothed across the contract term for TCO
- Residual value remains contract metadata and is not automatically counted as a running cost
- Insurance premium is allocated over its covered period; payment cadence/date remains informational
- Road tax is allocated over its validity period
- Validity-based expenses such as vignettes are allocated across the covered period
- Dated one-time expenses remain in their booked month; year-only entries are allocated across the year

## Implemented – Vehicle Master Data, Documents & Warranty

- Vehicle details: VIN, registration number, make/model, first registration, type approval, power and weights
- Registration-document upload with PDF text extraction and optional OCR fallback
- General vehicle-document storage
- Financing-contract and attachment storage
- Insurance/supporting document storage
- Warranty limits for vehicle, EV components and high-voltage battery
- Remaining warranty time/distance exposed together with live odometer data

## Implemented – Configuration Recovery Metadata

- Successful ConfigEntry data/options are stored as a per-vehicle SQLite recovery snapshot
- ConfigEntry remains the live runtime source of truth
- Previous known-good snapshot is retained if a later setup fails before completion
- Vehicle rows protected by recovery snapshots are not removed by orphan cleanup
- Setup flow offers recovery when an unclaimed stored vehicle snapshot exists
- Recovery recreates the ConfigEntry with the original `vehicle_id` and stored source mapping/options
- Global home tariffs remain central master data and are excluded from snapshots
- Auto-detected Ford plug state remains runtime-only and is rediscovered

## Implemented – Route Map Metadata

- Last Route and Route History expose explicit start/end coordinates
- Geometric centre remains available as explicit `center_*` metadata
- Home Assistant `latitude` / `longitude` now represent the displayed route start
- Existing GeoJSON and OSRM/raw geometry handling remains compatible

## Implemented – Naming Cleanup

- Last-trip SOC recovery display name standardized to **Rekuperation der letzten Fahrt** / **Recuperation in last trip** while retaining stable entity identity

---

# Version 2.7 – Released (Build 27039)

**Beta 6 complete:** Pre-release `2.7.0-beta.6-r5`, Build `27027`, published 2026-11-08. It includes vehicle-cost PDF/OCR import and improvements, dynamic charging-price subunit support (ct/kWh, Rp/kWh) and charging tariff diagnostics. Beta 6 is frozen; further changes start on branch `2.7.0_Beta.7`.

**Stable 2.7.0:** Build `27039`. Includes dynamic charging tariffs, route export, parking GPS and OSRM safeguards, charging-session lifecycle fixes, and the shared-entity ownership correction. See [release notes](RELEASE_2.7.0.md).

## Beta 7 – Completed: Parking GPS Reliability

Tracked in [Issue #91](https://github.com/weberdomi-ctrl/ford-triplog/issues/91).

- Investigate the 2026-11-08 real-world trip starts that logged `fallback_vehicle_in_zone:zone.home:odometer_changed` and `fallback_vehicle:position_mismatch_6236m` with `protected=False`.
- Ensure ignition-OFF GPS is corrected with a later credible vehicle GPS fix at Smart Trip timeout and stored for the next departure.
- Check odometer/timestamp/location consistency, parking snapshot persistence and the 2 km correction guard before changing the algorithm.
- Keep the verified parked position as an immutable next-trip origin where plausible; never replace it with the centre of Home/Work, stale REST data or post-parking phone movement.
- Add unit/regression scenarios and validate on live out-and-back trips.

## Post-2.7 – Validation / Follow-ups

- External Tibber/evcc tester reported matching charging results in [Issue #70](https://github.com/weberdomi-ctrl/ford-triplog/issues/70); continue optional diagnostics checks for `dynamic_price_status`, interval count and metered energy across price changes and paused charges.
- Retain the existing vehicle charging-energy priority until an actual error is demonstrated. Do not reinterpret calculated charging losses without considering Ford status versus SOC-based estimates.
- Consider further route, metadata and TCO/reporting refinements in 2.8.
- EV-versus-ICE cost comparisons remain a separate optional feature request (Issue #75), not part of the initial GPS fix.

---

# Version 2.8 – Stable Release (Build 28011)

See [release notes](RELEASE_2.8.0.md).

## Implemented – Triplog Sidebar Panel

- Administrator sidebar panel with vehicle and day selection, previous/next day navigation
- Day summary tiles: distance, driving time, energy used, consumption, charged energy, charging cost
- Timeline of drives, stops and charges with compact addresses
- Journey map next to the timeline with one color per drive; single-drive routes on selection
- Light, dark, automatic and Swiss aerial-imagery map styles
- Live row for a charge in progress
- Vehicle picture from the vehicle integration where available
- Editing of charge costs, receipts and stop details in the panel
- Optional Lovelace statistics dashboard template (removed in 2027.1.0; replaced by the panel tabs)

## Implemented – Route Tracker

- Optional secondary GPS tracker per vehicle (Issue #114)

## Implemented – Charging Tariffs and Receipts

- Default currency and European currencies for home tariffs (Issue #113)
- `p/kWh`, `pence/kWh`, `GBX/kWh` and `£/kWh` price sensors for GBP
- Custom receipt parser profile management

## Implemented – Reliability and Maintenance

- Vehicle selection restored after restarts
- Zone tariffs cached in memory; no SQLite access in the event loop for charging costs
- Single CI workflow running all tests and lint checks

---

# Version numbers

The 2.9 series will be released as stable **2027.1.0** (planned January 2027). Later releases use calendar versions like Home Assistant (`YYYY.M.N`, betas `YYYY.M.NbN`). Items listed below as 3.x are planned for later calendar releases; breaking changes are announced in the release notes.

---

# Version 2.9 – Planned

## Route Quality

- Filter implausible first phone GPS points before OSRM matching (Issue #101)

## Triplog Panel – Receipt Capture

- Phase 2 of Issue #110: add an expense from a photo or PDF directly in the panel, reusing the existing PDF/OCR parsing, with a review step before saving

## Costs

- Optional EV-versus-combustion cost comparison (Issue #75)

## Groundwork – Separating Core and Vehicle Adapters

Preparation for 3.x. Behaviour and stored data stay unchanged for existing installations.

- Define a vehicle-adapter interface for what the core needs from a vehicle source: ignition, odometer, SOC, position, charging state and optional capabilities
- Move Ford-specific logic behind a Ford adapter: FordPass/Ford Connect discovery, Ford GPS timestamps, Ford Last Charge reconciliation and physical plug-state detection (today spread across the coordinator, charging, journey and identity modules)
- Keep a generic adapter for entity-based sources, as already used for the JAC E30X
- Capability flags instead of source-name checks, so the core asks "does this vehicle report a last-charge session?" rather than "is this FordPass?"
- Split the options flow and the sensor platform into smaller modules
- Regression tests for the core with a Ford and a generic adapter

---

# Version 2.9 – Trip Climate Context (Beta)

Status: first test builds `2.9.0-beta.1` (Build 29001) and `2.9.0-beta.2` (Build 29002) were built from `release/2.9.0b1` on top of 2.8.0. Ported onto the `2.9.0` development branch on 2026-12-15. Not yet tested on the road.

Goal: explain consumption differences per trip with outside temperature and preconditioning. Ford does not expose the vehicle ambient temperature for the Explorer EV (MEB), neither in the FordPass app nor through the API.

## Implemented – Outside Temperature per Trip

- Optional temperature entity (sensor or weather entity) under Settings → Vehicle sensors
- Optional checkbox: query Open-Meteo (free, no API key) at the vehicle GPS position, rounded to about 1 km, 8 s timeout
- Open-Meteo first when enabled; the selected entity is the fallback
- Stored per trip: `start_outside_temp_c`, `end_outside_temp_c`, `avg_outside_temp_c`, source of each value
- Values are taken at ignition ON and at the trip-end capture

## Implemented – Preconditioning Context per Trip

- Auto-detected FordPass entities on the vehicle device: `remotestartstatus` (Active/Inactive) and `remotestartcountdown` (remaining minutes, starts at 30)
- Field test 2026-12-15: the FordPass `RC Start` switch and the remote-start status also follow "climatise now" from the vehicle menu, within about 20 s. Normal heating while driving does not change them.
- Only the state around ignition ON counts as preconditioning; switching it on while driving does not
- A finished session still counts when the trip starts within 15 minutes
- Stored per trip: `preconditioned`, `preconditioning_minutes`, `preconditioning_on_grid` (plug connected during the session), `preconditioning_running_at_start`, `preconditioning_remaining_minutes`
- Plug state at trip start: `start_plug_connected`, `unplugged_minutes_before_start`

## Implemented – Display and Export

- Triplog panel: trip details show outside temperature (start → end) and preconditioning (duration, grid or battery)
- Trip CSV export: new climate columns
- Tests: `test/test_trip_climate_r29.py`

## Open

- Road test with real trips (cold start with and without preconditioning, plugged and unplugged)
- Choose the default temperature source (Open-Meteo, weather entity or local sensor)
- Preconditioning sessions are kept in memory only; a Home Assistant restart during preconditioning loses the session start
- Consumption comparison by temperature band and preconditioning (statistics/dashboard)
- Background observation: ADAC and others report noticeably more winter range after preconditioning on the grid

---

# Version 3.x – Triplog: Manufacturer-neutral

Version 3.x renames **Ford Triplog** to **Triplog** so vehicles from other
manufacturers can be integrated on top of the adapter groundwork from 2.9.

## Rename

- Stage 1: display name, panel, documentation and GitHub repository become "Triplog"; the internal domain `ford_triplog`, entity IDs, services and the storage path stay unchanged
- Stage 2, only with a full migration: a new `triplog` domain that takes over existing configuration entries, the SQLite database, receipts, documents and entity IDs
- Check the Marketplace/HACS listing and repository redirect before renaming

## Further direction

- Manufacturer-neutral Triplog core
- Vehicle-specific read-only adapters
- Ford adapter based on the current Ford data-source model
- Research into additional vehicle backends where stable read-only data
  access is technically feasible
- Continued investigation of a possible JAC adapter/API source

Additional future development areas include:

- Further multi-vehicle/source-adapter improvements
- Maintenance tracking
- Long-term history improvements
- Additional database-backed reporting options

---

# Version Overview

| Version | Status | Focus |
| ------- | ------ | ----- |
| 1.5 | Released | Charging locations, Smart Trip, documentation |
| 1.6 | Released | Automation, charging database improvements, dashboards |
| 1.7 | Released | Journey improvements, maintenance, charging integration |
| 1.8 | Released | Charging costs, energy tracking, reporting |
| 1.9 | Released | Pause management, receipts, charging site improvements |
| 2.0.0 | Released | GPS Route Tracker |
| 2.0.1 | Released | Daily History, Journey History, Route History, Charging History |
| 2.0.2 | Released | Top Statistics, Route Tracker improvements, optional OSRM route matching |
| 2.0.3 | Released | Translation cleanup, Top Locations, Top Routes, location resolution and 2.0.x consolidation |
| 2.1 | Released | SQLite storage backend, selectable JSON/SQLite reads, migration validation, SQL-based statistics and runtime optimization |
| 2.2 | Released | CSV exports, maintenance tools, pause receipts, History reliability and continued JSON/SQLite validation |
| 2.3 | Released | SQLite-only storage, direct device-tracker GPS, improved trip-end GPS, dense OSRM matching and Route maintenance |
| 2.4 | Released | Charging reliability, recuperation/monthly statistics, user-defined places, Journey rebuild reliability and vehicle-source health |
| 2.5 | Released | Multi-vehicle storage/runtime, vehicle selector, plug-aware Ford charging and Route Tracker source guard |
| 2.6 | Released | Vehicle costs/TCO, documents/warranty, route-map metadata and configuration recovery |
| 2.7 | Released | Dynamic tariffs incl. ct/kWh / Rp/kWh, external charging meters, route export, protected parking GPS, OSRM safeguards and charging reliability |
| 2.8 | Stable | Triplog sidebar panel, second Route Tracker phone, European tariff currencies, parser profile management, persistent vehicle selection |
| 2.9 | Planned | Trip climate context (outside temperature, preconditioning; in beta), FordPass charge log, zone names in the panel, phone GPS start filtering, receipt capture in the panel, EV-vs-ICE comparison, groundwork for core/adapter separation |
| 3.x | Planned | Rename to Triplog, manufacturer-neutral core with vehicle adapters |
