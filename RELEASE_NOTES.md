# Ford Triplog 2.8.0 — Stable Release (Build 28011)

Ford Triplog 2.8.0 adds the Triplog sidebar panel with a day timeline, journey map and live charging row, an optional second phone for the Route Tracker (#114), European currencies and pence price sensors for home tariffs (#113), and custom receipt parser profile management. The selected vehicle now survives restarts, and charging-cost lookups no longer touch SQLite in the event loop.

**Full release notes and upgrade instructions:** [RELEASE_2.8.0.md](RELEASE_2.8.0.md)

---

# Ford Triplog 2.7.0 — Stable Release (Build 27039)

Ford Triplog 2.7.0 brings dynamic charging tariffs, route export, and reliability improvements for parking GPS, route matching, vehicle entities and charging-session accounting.

## Highlights

- **Dynamic charging tariffs:** Configure a Home Assistant price entity per vehicle and charging location. Account for price changes during a charging session when suitable price and energy measurements are available. Supported units include EUR/kWh, CHF/kWh, ct/kWh and Rp/kWh.
- **External charging energy meters:** Use a compatible Home Assistant/evcc or wallbox energy sensor for billed electricity, including charging losses and any preconditioning energy drawn from the grid, while keeping vehicle-reported energy separate.
- **Charging lifecycle:** Preserve one plug session across pauses and resumptions. Distinguish charging completion from physical unplug, use active energy-transfer duration in statistics, and reconcile Ford Last Charge data.
- **Parking GPS:** Reliably retain verified ignition-OFF parking positions for the next journey start, including safely validated delayed Ford GPS updates.
- **OSRM routes:** Reject bad map-matching chunks and artificial jumps, and fall back to raw GPS where needed. Previously archived bad geometry is guarded on display without modifying raw GPS or odometer-based trip distance.
- **Other improvements:** Route export, locale-aware date inputs, currency labels, and shared entities on fresh installations even when the first vehicle's SQLite ID is not 1.

## Field validation

- Multiple real-world Home Assistant trips confirmed protected parking starts, successful route storage, and plausible route geometry.
- An overnight AC session with interrupted charging and later unplug was retained as one session and finalized after disconnect.
- An external evcc user reported that charging results from Ford Triplog and evcc matched after installing the ct/kWh support. This is user feedback; complete interval diagnostics have not been independently verified.
- Automated regression coverage includes OSRM geometry, parking GPS, shared entity ownership, and unplug/charging-duration behavior. All 12 release-branch checks passed, including HACS validation, Hassfest and regression workflows.

## Known limitations

- Phone GPS inaccuracies can still produce small route artifacts, particularly around the start or end. Further phone GPS filtering is planned for 2.8 (issue #101).
- An optional EV versus combustion-engine cost comparison remains a future enhancement (issue #75).
- FordPass updates may arrive late; expected GPS timeout/fallback messages are logged as INFO.
- Cross-currency conversion is not supported. External meter quality and availability affect billed-energy accuracy.

## Upgrade

1. Back up Home Assistant configuration and the Ford Triplog SQLite database, including linked files and receipts.
2. Install the stable `2.7.0` release through HACS after its tag and release have been published, or update the integration manually.
3. Restart Home Assistant and verify that both `manifest.json` and `const.py` show `2.7.0` (build `27039`).
4. Confirm existing trips, journeys, charges, vehicle history, and configured price/meter entities are preserved.

No forced SQLite migration, vehicle-ID renumbering, or retroactive rewriting of archived trips is required.

Please report any unexpected behavior with anonymized logs and the Home Assistant/Ford Triplog versions.

---

# Ford Triplog 2.7.0-beta.7-r9 — Pre-release candidate (Build 27037)

This Beta 7 candidate includes the charging plug-session end fix from R7, stricter Ford GPS parking-anchor recovery from R8, and the charging-duration display fix from R9. The actual energy-transfer end is now distinguished from a later unplug: the last-charge duration, charging history, averages and Journey summaries show actual charging time, while the plug-out timestamp remains available separately.

**Not a stable release.** Automated checks have passed and the observed overnight charging-time case was verified in Home Assistant. More field testing of delayed Ford GPS and resumed charging is recommended. Back up your Home Assistant configuration and Ford Triplog database before upgrading.

**Full release notes and installation/testing instructions:** [BETA7_R9_RELEASE_NOTES.md](docs/releases/2.7.0/BETA7_R9_RELEASE_NOTES.md)

---

# Ford Triplog 2.7.0-beta.7-r6 — Pre-release candidate (Build 27034)

This Beta 7 candidate resolves [issue #96](https://github.com/weberdomi-ctrl/ford-triplog/issues/96): fresh single-vehicle installations no longer lose all shared sensors, binary sensors and selects when the first vehicle receives a SQLite `vehicle_id` other than 1. It includes the Beta 7 R1–R5 parking GPS fixes, and resets stale TCO units when there is no active contract for the selected vehicle.

**Not a stable release.** The first-owner handover and the affected reporter's installation still require field verification. There is no database migration or automatic rewrite of archived trips. Back up the Home Assistant configuration and `ford_triplog.db` before installing.

**Full release notes and installation/testing instructions:** [2.7.0-beta.7-r6 release](https://github.com/weberdomi-ctrl/ford-triplog/releases/tag/2.7.0-beta.7-r6)

---

# Ford Triplog 2.7.0-beta.3 — Pre-release

This beta corrects the currency preselection for newly entered vehicle costs.

- New financing, insurance, road-tax and vehicle-expense forms use the currency configured in Home Assistant as their initial default.
- Previously stored amounts and currencies remain unchanged, even if the Home Assistant currency is changed later.
- Manually chosen or document-extracted currencies are retained.
- No currency conversion is included; cross-currency conversion is deferred to the 2.8 roadmap.
- Dynamic charging tariff logic is unchanged.

Back up your Ford Triplog database and Home Assistant configuration before upgrading.

---

# Ford Triplog 2.7.0-beta.2 — Pre-release

This beta fixes version metadata and TCO currency display issues reported during beta.1 testing.

- Correct version in `manifest.json` and `const.py`.
- TCO sensor units follow stored currency values (e.g. EUR/month).
- Mixed-currency financing/overview totals are not displayed as a misleading single-currency amount; currency conversion is not yet supported.
- Dynamic charging tariff logic is unchanged from beta.1. Live tariff charging sessions still need field validation.

Back up your Ford Triplog database and Home Assistant configuration before upgrading.

---

# Ford Triplog 2.7.0-beta.1 — Pre-release

This is a **beta release** intended for testing. Back up your Ford Triplog database and Home Assistant configuration before upgrading.

## Highlights

- **Dynamic charging tariffs:** use a suitable Home Assistant price entity instead of relying only on fixed seasonal tariffs. The charging-cost calculation is designed to account for price changes during a charging session, subject to available energy and price data.
- **Vehicle-specific charging tariffs:** configure tariffs per vehicle and charging location, including Home Assistant zones.
- **Charging-cost persistence:** calculated costs are retained after Home Assistant restarts rather than silently being recalculated from a later tariff value.
- **Route export:** additional route export capabilities.
- **Reliability fixes:** improved handling of malformed legacy JSON in stored route data, and fixes around tariff migration and configuration handling.

## Test status

- Dynamic tariff calculation and cost persistence were tested with simulated Home Assistant price data and a test charging session.
- Home Assistant startup logs showed no obvious Ford Triplog initialization, SQLite, or JSON errors in the reviewed environment.
- **Not yet verified:** a complete real-world charging session with a live dynamic tariff provider; all upgrade paths and tariff/zone combinations.

## Known scope limits

- The optional EV-versus-combustion-vehicle cost comparison requested in issue #70 is **not included** in this beta.
- This beta should not be treated as a stable release.

## Feedback

Please report the Home Assistant version, Ford Triplog version, tariff sensor entity, price unit, charging start/end times, charged energy, expected cost, actual cost, and relevant logs (with personal data removed).

Related request: https://github.com/weberdomi-ctrl/ford-triplog/issues/70


---

# Ford Triplog 2.6.0

**Final release: Build 26055**

Ford Triplog 2.6 extends the 2.5 multi-vehicle foundation with a complete local vehicle-cost/TCO layer, vehicle master data and documents, warranty tracking, richer route-map metadata and SQLite-backed recovery of vehicle ConfigEntries.

The release remains local-first: Triplog history, cost records, vehicle metadata and recovery snapshots stay in the local Ford Triplog SQLite database; uploaded documents remain on the Home Assistant filesystem and are linked through stored metadata.

## 💰 Vehicle costs and TCO

A new **Costs** area is available per selected vehicle.

Supported cost groups include:

- Financing / leasing
- Insurance
- Road tax
- Service / maintenance
- Repairs
- Tyres and wear
- Care and accessories
- Vignettes and road tolls
- Other vehicle expenses

Costs are stored strictly per `vehicle_id`.

The combined TCO view reports:

- Financing
- Insurance
- Road tax
- Fixed-cost subtotal
- Maintenance / repairs
- Tolls / vignettes
- Other vehicle expenses
- Effective charging costs
- Variable-cost subtotal
- Total costs
- Driven distance
- Fixed cost per kilometre
- Total cost per kilometre
- Rolling monthly breakdown
- Yearly summaries

A month/year with zero driven distance does not produce a misleading division-by-zero cost/km value.

## 🧮 Economic allocation instead of payment-month spikes

TCO follows the period a cost economically belongs to.

- Leasing contract payments are smoothed over the contract duration for TCO.
- A larger first/special leasing payment is therefore distributed across the term instead of creating one artificially expensive month.
- A leasing residual value is retained as contract information and is not automatically treated as a running cost.
- Insurance uses its policy premium/validity period as the TCO basis. Payment frequency, payment amount and first payment date remain available as descriptive cash-flow information.
- Road tax is allocated across its validity period.
- Validity-based expenses such as vignettes are distributed across their covered period.
- Normal one-time expenses such as a service or repair are assigned to their stored date; year-only entries are distributed across that year.

## ⚡ Charging cost integration

Charging is not duplicated into a separate cost subsystem.

The TCO overview reads the existing monthly charging statistics and therefore uses the same effective charging cost already stored by Ford Triplog. When a receipt/billed amount has corrected a charging session, that effective value remains authoritative for TCO as well.

## 📄 Financing and document-assisted entry

Financing/leasing contracts can be entered manually or assisted by a document upload.

- PDF, JPG, PNG and WEBP are supported.
- Digitally generated PDFs use their text layer when available.
- Scanned/image-only documents can use the configured OCR service as a fallback.
- Recognized fields are suggestions and remain user-reviewable before saving.
- Main contracts and additional attachments are stored locally and exposed through authenticated Home Assistant document URLs.

## 🛡️ Insurance and road tax

Insurance policies can store provider, policy number, validity, premium, payment cadence, payment amount, first payment date and notes. Document-assisted extraction is available for supported policy/invoice layouts.

Road-tax entries store validity period, annual tax, currency, authority and notes. Both insurance and road tax feed the monthly TCO view.

## 🧾 Maintenance, tolls and other expenses

Vehicle expenses can be managed separately as maintenance, toll/vignette or other costs.

Expense records support date/year, optional validity period, description, provider/country, odometer value, notes and optional PDF/image receipt. The Cost History sensor exposes the individual entries newest-first together with signed document links.

## 🚘 Vehicle master data, documents and warranty

Ford Triplog 2.6 adds a separate vehicle-data area.

Stored master data can include VIN, registration number, make/model, first registration, type approval, power and vehicle weights. Registration documents can be uploaded and used to prefill these values through their text layer or optional OCR.

Additional local vehicle documents can be stored for CoC/IVI, service, warranty and other purposes.

Warranty tracking is available independently for:

- Vehicle warranty
- EV components
- High-voltage battery

Each can carry a year limit and/or mileage limit. The shared Vehicle Details sensor combines stored data with the selected vehicle's live odometer to expose remaining warranty time and kilometres where possible.

## 🗺️ Route-map start and endpoint metadata

Last Route and Route History now expose:

- `start_latitude` / `start_longitude`
- `end_latitude` / `end_longitude`
- `center_latitude` / `center_longitude`

The normal Home Assistant `latitude` / `longitude` attributes now point to the first displayed route coordinate. This makes generic map cards open at the beginning of the drive instead of at the geometric centre.

The route `geojson` remains unchanged and continues to prefer accepted OSRM geometry when available, with raw route data preserved separately.

A Google-free Home Assistant dashboard can therefore use a Leaflet/OpenStreetMap card such as `ha-map-card` directly against the route sensor's `geojson` attribute.

## ♻️ Recuperation naming

The last-trip SOC recovery sensor is displayed as **Rekuperation der letzten Fahrt** in German and **Recuperation in last trip** in English. Translation/unique entity identity remains stable so existing dashboards and automations are not intentionally renamed at the entity-registry level.

## 🛟 SQLite-backed vehicle configuration recovery

After a vehicle ConfigEntry completes setup successfully, Ford Triplog stores a recovery snapshot in SQLite containing the ConfigEntry data/options needed to reconstruct the vehicle source mapping.

Important behavior:

- The Home Assistant ConfigEntry remains the live source of truth.
- A new snapshot is stored only after complete setup succeeds, preserving the previous known-good snapshot if a future configuration fails during setup.
- Global home tariff periods are not duplicated into the snapshot.
- The automatically discovered Ford plug-state entity is not stored; it is rediscovered at runtime.
- A database vehicle with a recovery snapshot is preserved if its ConfigEntry is missing instead of being removed as an orphan.
- When **Add Integration → Ford Triplog** detects an unclaimed snapshot, it offers **Recover vehicle configuration** or **New vehicle**.
- Recovery recreates the ConfigEntry with the stored `vehicle_id`, source mappings and options, preserving the existing Triplog history for that vehicle.
- A vehicle deliberately removed through Home Assistant still follows the normal removal path; recovery is intended for accidental/lost ConfigEntry scenarios, not to override an explicit deletion workflow.

## 🗃️ Storage additions

The existing SQLite database remains the sole productive datastore. 2.6 adds vehicle-scoped tables for financing, financing documents, vehicle details/documents, warranties, insurance, road tax, variable expenses and ConfigEntry recovery snapshots, plus a canonical monthly cost view used by the TCO sensor.

No manual database conversion is required.

## 🧪 Release validation

The 2.6 development line was exercised with two separate vehicle contexts (Ford and JAC), vehicle-scoped histories/costs, route display changes and the new recovery snapshot schema. Final public release build: **26055**.

## ⬆️ Upgrade notes

Ford Triplog 2.6.0 is designed as a direct upgrade from 2.5.x.

- Install the new integration files and restart/reload Home Assistant normally.
- SQLite schema additions are created automatically.
- Existing vehicle IDs and historical records remain unchanged.
- Existing dashboards continue to use the shared vehicle-context entities.
- New TCO, vehicle-data and warranty entities become available after the upgrade.
- Route cards can continue using the existing `geojson`; they can optionally take advantage of the new start/end/centre attributes.

Final public release build: **26055**.

------------------------------------------------------------------------

# Ford Triplog 2.5.0

**Final release: Build 25023**

Ford Triplog 2.5 introduces production multi-vehicle support and strengthens charging-session and GPS-route reliability. The release keeps the SQLite-only local-first architecture from 2.3/2.4 while extending it so Trips, charging sessions, Journeys, Routes and related metadata can be kept separate for multiple vehicles.

Existing 2.4 data remains compatible. The database migration assigns legacy records to the original vehicle and does not require a manual conversion.

## 🚙 Multi-vehicle architecture

Ford Triplog can now run multiple vehicle ConfigEntries against the same local database.

Each vehicle receives a stable internal `vehicle_id`, and vehicle identity can be discovered from Home Assistant registry data where available, including:

- VIN
- display name
- manufacturer
- model
- source integration

The main Triplog UI keeps one shared entity set instead of creating a complete duplicate dashboard for every vehicle. A vehicle selector changes the active dashboard/history context, and options/manual actions follow the selected vehicle.

Vehicle-scoped storage covers the operational Triplog data, including Trips, charging sessions, Journeys, Routes, current/last caches, metadata and receipts where applicable.

Ford Connect remains the recommended source for Ford vehicles. The 2.5 multi-vehicle architecture is entity-based, so other compatible Home Assistant vehicle sources can also be used when they expose the required states. Ford-specific capabilities remain limited to Ford sources.

## ⚡ Physical plug-aware Ford charging sessions

Ford Connect/FordPass vehicles can now use an automatically discovered physical EV plug-state entity when one is available on the same Home Assistant device.

This solves a real charging edge case: a vehicle can finish charging, remain physically plugged in and later resume a short transfer segment, for example because of preconditioning or battery management.

With a valid physical plug state:

- `IN_PROGRESS -> COMPLETED/READY -> IN_PROGRESS` can remain one physical charging session while the plug stays connected.
- An explicit `DISCONNECTED` / unplugged state closes the physical session.
- Temporary `unknown`, `unavailable` or unsupported plug values retain the last valid physical state instead of forcing a false session end.
- Energy from resumed transfer segments can be accumulated into the same stored charging session.

Sources without this Ford plug-state capability keep the existing charging-state lifecycle unchanged.

## 🛰️ Route Tracker source guard

Ford Triplog 2.5 adds a spatial consistency guard between the optional Route Tracker source and the vehicle GPS.

A phone/device tracker is useful while the phone is travelling with the vehicle, but it can become invalid if the vehicle is moved independently, for example during a workshop visit.

At Trip completion, when both sources are available:

- Ford Triplog compares the auxiliary Route Tracker position with vehicle GPS.
- If the sources differ by more than 250 m, vehicle GPS is authoritative.
- Auxiliary phone/device-tracker route points are discarded for the completed route.
- If the auxiliary source had previously replaced a provisional Trip start, the original vehicle start is restored.
- The resulting Trip keeps the vehicle odometer/distance data and trustworthy vehicle position instead of creating an impossible long-distance phantom route.

When both sources remain geographically consistent, normal Route Tracker recording and OSRM processing continue unchanged.

## 💾 Vehicle-aware SQLite storage

The local database schema now contains vehicle identity and vehicle-scoping information. Existing records from earlier releases are migrated non-destructively to the original vehicle context.

Home charging tariff periods are also stored globally in SQLite so multiple vehicle ConfigEntries use one consistent tariff definition instead of carrying duplicated configuration copies.

The local-first policy remains unchanged:

- SQLite is the sole productive datastore.
- Receipts remain local files linked through stored metadata.
- Raw GPS points remain separate from OSRM-matched geometry.
- No external database service is required.

## 🧪 Real-world validation

The final 2.5 test cycle covered:

- multiple active vehicles using separate vehicle identities and history
- normal everyday Trips and multi-Trip Journeys
- dense phone GPS route recording and OSRM matching
- Ford charging completion followed by a later charging resume while still physically plugged in
- a workshop scenario where the configured phone tracker remained roughly 27 km away while the vehicle was repeatedly switched on and moved locally
- correct rejection of the detached phone route while preserving the vehicle Trip and odometer distance
- database integrity and clean current Trip/Journey/Charge state after testing

The final public release build is **25023**.

## ⬆️ Upgrade notes

Ford Triplog 2.5.0 is designed as a direct upgrade from 2.4.x.

No manual database conversion is required. A backup of `ford_triplog.db` is still recommended before upgrading, as with any storage release.

Existing dashboard entity IDs remain stable. After adding more than one vehicle, the shared Ford Triplog vehicle selector controls which vehicle is shown by the shared dashboard/history entities.

Ford-specific physical plug-state handling is discovered automatically when supported; there is no additional plug-state field to configure manually.

------------------------------------------------------------------------

# Ford Triplog 2.4.0

**Final release: Build 24405**

Ford Triplog 2.4 focuses on charging-data reliability, recuperation and monthly statistics, reusable Journey places, safer Journey maintenance and vehicle-source health monitoring.

The release keeps the SQLite-only local-first architecture introduced in 2.3. Existing stored Trips, charging sessions, Journeys, Routes, receipts and metadata remain compatible.

## ⚡ Charging and energy handling

Charging-session handling has been extended without replacing the proven live start/stop model.

- Charging type (`AC_BASIC` / `DC_FAST`) is retained when available.
- Start-SOC can be stabilized after charging begins to reduce BMS-related SOC jumps.
- The last valid live charging snapshot is preserved if Ford clears values immediately after a manual stop.
- End-SOC, charging type and charger-energy data are captured at completion when available.
- Technical energy values remain separated by source instead of silently replacing one another.
- Ford Last Charge can later confirm or correct the matching completed session.
- Receipt/billed energy has highest priority for charging-cost calculations.

This improves manual-stop handling, delayed Ford data and consistency between displayed billed energy and billed cost.

## ♻️ Recuperation and driving statistics

Trips now expose SOC-based net recuperation values:

- `soc_recovered`
- `regenerated_energy_kwh`

The existing signed net-energy and consumption calculation remains unchanged.

New recuperation statistics include:

- total recovered SOC
- total SOC-derived net recuperated energy
- recuperation-trip count
- average recuperation
- top recuperation Trip

Ford Triplog 2.4 also adds monthly driving statistics with distance, Trip count, Journey count, driving time, net battery energy, average consumption and recuperation, plus a monthly driving-statistics CSV export.

The recuperation values represent net SOC gain over the complete Trip and are not a measurement of every regenerative-energy event during the drive.

## 📊 Monthly charging statistics

A new monthly charging overview separates charging into:

- Home
- Work
- External

For each category Ford Triplog tracks energy, cost and charging-session count.

The statistics also provide:

- current-month totals
- rolling monthly history
- yearly summaries
- monthly charging-statistics CSV export

Energy selection follows the same provenance rules as the stored charging sessions, with billed energy preferred where available.

## 📍 User-defined places

Ford Triplog 2.4 introduces reusable user-defined places for Journey pauses.

A place can contain:

- name
- category
- description
- latitude / longitude
- matching radius
- optional MDI icon

Places can be created directly from an existing Journey pause.

When a later pause occurs inside the configured radius, Ford Triplog can automatically reuse the saved place information. Manual pause edits remain authoritative.

Near-identical place creation is guarded to reduce accidental duplicates.

## 🧹 Journey rebuild reliability

Journey maintenance received several fixes discovered during full-history rebuild testing.

- Full rebuild runs as a Home Assistant background task instead of blocking the options flow.
- A central non-queuing guard allows only one Journey maintenance operation at a time.
- Repeated or queued rebuild requests no longer delete newly rebuilt Journeys and start again.
- Near-identical historical duplicate Trips are filtered deterministically before rebuilding.
- Short historical Trip/charging timestamp overlaps can be reconciled during maintenance when the locations match.
- The additional overlap tolerance is maintenance-only; normal live Journey matching remains unchanged.

The final rebuild test used 326 stored Trips and 51 charging sessions. Two duplicate Trips were identified and skipped, and the remaining history rebuilt cleanly.

## 📡 Vehicle-source health monitoring

Ford Triplog now monitors the configured live vehicle-source entities.

Health states are:

- `healthy`
- `degraded`
- `grace_period`
- `unavailable`
- `unknown`

A complete outage is declared only when all monitored live entities remain unavailable for 20 minutes.

Ford Last Charge is intentionally excluded from this live-source health check.

New Home Assistant entities provide:

- a connectivity binary sensor for automations
- a translated status sensor for dashboards and badges
- dynamic icons for the current health state

After the 20-minute grace period Ford Triplog creates one Home Assistant Persistent Notification for the continuous outage. Recovery resets the notification state so a later independent outage can notify again.

The complete flow was tested in Home Assistant from healthy → grace period → unavailable → notification → staggered recovery → healthy.

## 📅 Multi-day Journey History

Ford Triplog keeps a multi-day Journey as one continuous Journey, but Daily History and Top Day now split its contents by the local calendar date of the individual Journey items.

This fixes cases where a Journey started on one day and continued after midnight, causing all Trips to appear under the Journey start date.

For example, a two-day Journey can now remain one Journey while:

- Trips from day 1 appear in day 1 History
- Trips from day 2 appear in day 2 History
- Day-specific distance, duration and counts are calculated from only the items belonging to that day
- The History date selector includes both calendar days
- Overnight gaps are not counted as driving/day duration

The underlying Journey itself is not split or rewritten.

## 📤 Export and Home Assistant metadata fixes

- Date-filtered CSV exports now normalize Home Assistant string date values before comparison.
- The fix applies to Trip, Journey and charging-session exports.
- Home Assistant state metadata for recuperation and monthly charging sensors was corrected.
- Startup logging now reports the Ford Triplog version and build number.

## ⬆️ Upgrade notes

Ford Triplog 2.4.0 is designed as a direct upgrade from 2.3.x.

No manual database conversion is required.

SQLite remains the sole productive datastore. Existing legacy JSON data remains only as the already established migration/import source.

The vehicle-source health monitor begins with a 20-minute grace period for a complete source outage, so short Ford Connect interruptions do not immediately create alerts.

EVCC is not used as a fallback vehicle-data source in this release.

Final public release build: **24405**.

------------------------------------------------------------------------

# Ford Triplog 2.3.0

**Final release: Build 23048**

Ford Triplog 2.3 completes the SQLite storage migration and significantly
improves route recording, Journey reliability, charging-session recovery
and compatibility with current Home Assistant requirements.

The release keeps the local-first design: Trip, Journey, charging, route,
metadata and statistics data is stored locally in Home Assistant. Raw GPS
points remain preserved independently from OSRM-matched geometry, and OSRM
remains completely optional.

## 🗃️ SQLite-only production storage

SQLite is now the sole productive Ford Triplog storage backend.

Changes include:

-   new and changed Ford Triplog records are written to SQLite
-   parallel JSON production writes are removed
-   legacy JSON data remains available as a one-time migration/import source
-   persistent migration markers prevent completed imports from being
    scanned repeatedly after every Home Assistant restart
-   Trips, charging sessions, Journeys, Routes, caches, metadata and
    statistics are read from the local Ford Triplog database
-   receipt files remain on the Home Assistant filesystem and stay linked
    through stored receipt metadata

This completes the controlled JSON/SQLite migration that started in Ford
Triplog 2.1.

## 🚗 Vehicle data sources

Ford Triplog uses configurable Home Assistant entities as its vehicle data
sources.

For Ford Triplog 2.3, **Ford Connect is the recommended vehicle data
source**. Compatible FordPass entities can still be used where available.

FordPass is a community-maintained unofficial integration and was
temporarily affected by Ford backend changes in late August 2026. Ford
Triplog therefore does not assume that FordPass is the only possible Ford
vehicle source.

Source selectors also prevent Ford Triplog's own output entities from being
selected as inputs, avoiding accidental feedback configurations.

## 🛰️ Direct Home Assistant device tracker GPS

The Route Tracker can use a Home Assistant `device_tracker` entity directly
as a GPS source. This is especially useful with the Home Assistant Companion
App in high-accuracy location mode.

Supported Route Tracker source types include:

-   ABRP latitude/longitude entities
-   Home Assistant Companion App Geocoded Location
-   Home Assistant `device_tracker` GPS

The Route Tracker remains optional and independent from the Ford vehicle
tracker used for Trip detection and vehicle state.

## 💾 Active-route persistence

Dense high-accuracy traces are kept in memory for efficient recording and
are also protected by SQLite snapshots while a Trip is active.

-   active-route snapshots are written at most once per 60 seconds
-   a forced write occurs on Trip start
-   a forced write occurs on Smart Trip pause/resume
-   a forced write occurs during Home Assistant shutdown
-   the completed route is persisted when the Trip is finalized

This limits route loss after an unexpected Home Assistant interruption while
avoiding a database write for every individual GPS update.

## 📍 Improved Trip-end GPS selection

Route completion now compares the newest valid position from:

-   the configured Route Tracker source
-   the configured vehicle tracker

The freshest valid point is used as the authoritative endpoint. This
improves cases where the vehicle position is updated after ignition-off or
the phone tracker reaches the actual stopping point first.

A large difference between both sources is retained as a diagnostic warning
rather than automatically discarding the newer point.

## 🗺️ Dense OSRM route matching

High-accuracy tracking can produce hundreds or thousands of GPS points per
Trip. Ford Triplog 2.3 supports these traces by splitting them into
overlapping OSRM map-matching chunks below the common 100-coordinate request
limit.

-   chunks overlap to preserve continuous road geometry
-   each block is matched independently
-   successful geometries are merged into one route
-   the full original raw GPS trace is always preserved
-   OSRM requests use `tidy=false` so tracepoint diagnostics remain aligned
    with submitted GPS points

This fixes the previous HTTP 400 / `TooBig` failure for dense traces.

## 🧹 Route maintenance

Stored raw routes can be processed again through the currently configured
OSRM server. Available maintenance modes include:

-   rebuild the latest route
-   rebuild raw/failed routes
-   rebuild all stored routes

Raw GPS points are never removed by this workflow. Existing matched geometry
is replaced only after the new OSRM result passes the route plausibility
checks.

## 🧭 Last Tour and Last Route

The **Last Tour** view now represents the latest completed individual Trip
rather than duplicating a Journey/day aggregation.

The **Last Route** sensor follows the latest completed stored route and
refreshes safely through Home Assistant's event loop. Route attributes keep
raw-point information, geometry source, OSRM diagnostics and GeoJSON route
geometry.

The route entity's latitude/longitude values remain a map reference/centering
point; the actual driven line is provided by the GeoJSON geometry.

## ⚡ Charging-session recovery and Last Charge reconciliation

Charging recovery was strengthened for cases where Ford publishes final
charging information later than the local charging-state transition.

Ford Triplog 2.3 can:

-   recover stale/current charging sessions during startup
-   reconcile a delayed Last Charge dataset with an already archived session
-   repair matching archived sessions with exact Ford `plugInTime` and
    `plugOutTime` values
-   update start/end SOC and available session-energy values from the final
    Ford dataset
-   refresh dependent charging and Journey views after successful updates

This also fixes a Journey edge case where a locally recorded charging end
and the following Trip could overlap by only a few seconds. Exact Ford
timestamps are used where available and a small reconciliation tolerance is
applied when building the Journey timeline.

## 🔄 History and Journey refresh reliability

Several refresh paths were tightened so data appears without requiring a Home
Assistant restart or manual integration reload.

Improvements include:

-   Journey History refresh after stored Journey changes
-   Charging History refresh directly after charging data updates
-   automatic Journey rebuilding after relevant Trip/Charge changes
-   thread-safe Home Assistant update scheduling
-   thread-safe Top Charging refreshes

## 🧾 Receipt and OCR reliability

Receipt handling received additional runtime fixes:

-   synchronous OCR/parser exceptions are handled correctly
-   retry handling in the receipt workflow is more robust
-   OCR-derived charging-cost values can be identified with the appropriate
    cost source
-   translation placeholders used by the OCR workflow were corrected

## 🛡️ Home Assistant review fixes

Ford Triplog 2.3 also incorporates fixes identified during Home Assistant
review:

-   replaced external `async_timeout` usage with Python's built-in
    `asyncio.timeout()`
-   completed missing English configuration translations
-   normalized numeric entity values consistently, including `unknown` and
    `unavailable`
-   Trip energy calculations now use the configured usable battery capacity
    instead of a fixed 77 kWh value
-   remaining directory creation was moved away from the Home Assistant event
    loop
-   binary-sensor listener cleanup now follows the Home Assistant entity
    lifecycle and availability follows the coordinator
-   added missing UI metadata for `ford_triplog.rebuild_last_route`
-   removed documentation for entities that Ford Triplog does not provide
-   removed obsolete `trip_energy.py`
-   removed obsolete component-side `build_charging_database.py`; the
    maintained build utility remains under `tools/`

## 🐛 Final pre-release fixes through Build 23048

The final 2.3 testing cycle added several fixes discovered under real-world
Ford Connect, charging and receipt workflows.

-   Build 23040 fixed the Last Charge startup regression caused by remaining
    references to the removed `Charge._optional_float()` helper.
-   Temporary charging/ignition source states such as `unknown`,
    `unavailable`, `Unsupported` or missing values are ignored for transition
    handling so short Ford Connect outages do not fragment Trips or charging
    sessions.
-   Delayed Ford Last Charge data can correct the matching archived charging
    session even when it becomes available only after the normal completion
    reconciliation timeout.
-   Current German and English Electroverse receipts are parsed with a
    dedicated profile, including charging location, timestamps, billed energy
    and gross charging-session cost. Applied credit is retained separately
    from the actual charging cost.
-   Net recuperation is now included in Trip and lifetime energy statistics.
    A Trip whose SOC increases produces negative net battery energy instead of
    being clipped to 0 kWh, preventing systematic overstatement of average
    consumption.
-   Zero-distance Trips are excluded from distance-based energy/consumption
    statistics.
-   The default usable battery capacity is centralized at 77 kWh and written
    explicitly for new installations. Existing configured capacities are
    preserved.

The final release build is **23048**.


## 🧪 Real-world testing

The 2.3 pre-release has been exercised with extended real-world driving,
including:

-   long-distance driving days
-   multiple Alpine mountain-pass routes
-   multiple Trips within the same Journey
-   intermediate DC charging sessions
-   high-accuracy phone GPS traces containing thousands of points
-   chunked OSRM matching
-   Home Assistant restarts with existing SQLite data

The final Build 23048 completed everyday and real-world regression testing
before release.

## ⬆️ Upgrade notes

Ford Triplog 2.3 is designed to upgrade existing 2.1/2.2 installations
without manual database conversion.

Existing legacy JSON data remains available as a migration/import source, but
after migration normal Ford Triplog production storage is SQLite-only.

Existing raw GPS routes remain compatible and can be rebuilt later through
the Route maintenance workflow.

OSRM remains optional. Route recording continues to work without an OSRM
server.

Trip energy is calculated from SOC change and the configured **usable battery
capacity**. New installations default to 77 kWh. Existing installations keep
their configured value, so users upgrading from earlier versions should verify
that the stored capacity matches their vehicle if calculated kWh/100 km values
look implausible.

------------------------------------------------------------------------

------------------------------------------------------------------------

# Ford Triplog 2.2.0

Ford Triplog 2.2 focuses on practical data export, safer maintenance
tools and a more complete History workflow while retaining the parallel
JSON/SQLite storage architecture introduced in 2.1.

## 📤 CSV Export

Ford Triplog can now export the main stored history data directly from
the Home Assistant options flow.

Available exports include:

-   Trips
-   Journeys
-   Charging sessions

Each export supports an optional date range. If no date range is
selected, all available records are exported.

The generated CSV file can be downloaded directly through Home Assistant,
so users do not need to access the Home Assistant VM, container or
filesystem manually.

## 🚗 Configurable Vehicle Data Sources

Ford Triplog settings now allow the configured vehicle data-source
entities to be changed after initial setup.

This makes it possible to switch the Ford entities used by Ford Triplog
without reinstalling the integration or recreating the stored history.

## 🗑️ Invalid Charging Session Cleanup

A new guarded maintenance workflow can remove clearly invalid charging
sessions from the stored history.

Only suspicious sessions are offered for deletion, for example sessions
with zero vehicle energy or other strongly implausible data.

Before deletion, Ford Triplog shows the session details and requires
explicit confirmation.

After deletion:

-   dependent Journeys are rebuilt
-   statistics are recalculated
-   the stored last charging session is refreshed when required
-   existing receipt files are preserved

This avoids silently deleting documents while still allowing corrupted
or aborted charging records to be removed cleanly.

## ⏸️ Pause Receipt Management

Receipts can now be managed directly from a selected Journey pause.

Pause receipt features include:

-   direct PDF or image upload
-   multiple receipts per pause
-   optional receipt note
-   pause-specific receipt overview
-   open stored receipt
-   delete receipt with confirmation

OCR is intentionally not required for pause receipts. The receipt is
stored and linked directly to the selected pause.

## 🧾 Pause Receipts in History

Journey History now exposes pause receipts for the currently selected
History date.

Each pause receipt entry includes useful dashboard context such as:

-   pause title/category
-   start time
-   duration
-   location
-   pause costs
-   receipt filename/note
-   authenticated signed receipt URL

This allows dedicated Home Assistant dashboard cards for pause receipts,
similar to the existing charging-receipt History card.

Multiple receipts belonging to the same pause can be displayed together
without repeating the pause itself.

## 🕓 History Improvements

Ford Triplog 2.2 includes additional History reliability and display
improvements.

Changes include:

-   fixed Journey History date-selection/display issues
-   newest pauses are shown first
-   pause titles, notes and costs are available in Journey History
-   pause receipt data is synchronized with the selected History date
-   History selector refresh scheduling is safe with current Home
    Assistant thread-safety requirements

## 🌍 Translation and Options Flow Cleanup

The new export, maintenance and pause-receipt workflows are synchronized
across:

-   English fallback strings
-   English translation
-   German translation
-   Polish translation

Several dialog formatting, line-break and placeholder-validation issues
found during 2.2 testing were also corrected.

## ⚙️ Fixes and Reliability Improvements

-   Fixed thread-unsafe History selector refresh scheduling
-   Fixed Journey History date-selection/display issues
-   Fixed suspicious charging-session detection with stored Charge
    objects
-   Added complete SQLite deletion support for charging sessions
-   Fixed missing delete-dialog helpers and translation handlers
-   Fixed pause receipt detail navigation
-   Fixed pause receipt deletion flow
-   Fixed translation placeholder validation for charging-site database
    import
-   Preserved receipt files when invalid charging sessions are removed

## 🗃️ Storage Policy

Ford Triplog 2.2 continues the controlled storage transition introduced
in 2.1.

-   JSON and SQLite continue to be written in parallel
-   the selectable JSON/SQLite read backend remains available
-   JSON remains the compatibility and fallback path
-   no write-backend selector is introduced
-   the final SQLite-only production cutover remains planned for 2.3

## ⬆️ Upgrade Notes

Ford Triplog 2.2.0 is compatible with existing Ford Triplog 2.1.x
installations.

No manual storage migration is required.

Existing Trips, charging sessions, Journeys, Routes, receipts and
metadata remain compatible.

------------------------------------------------------------------------

# Ford Triplog 2.1.1

Ford Triplog 2.1.1 is a maintenance and bugfix release for the 2.1
storage release.

## 🐛 Fixes

-   Fixed the shared **History Date** selector not refreshing when new
    Journey or charging history becomes available while Home Assistant
    is running
-   New History dates now appear without requiring a Home Assistant
    restart or integration reload

## 🔧 Improvements

-   Pause management now lists the newest pauses first
-   Updated the Journey History dashboard example to display pause
    titles, notes and costs

## ⬆️ Upgrade Notes

Ford Triplog 2.1.1 is compatible with existing Ford Triplog 2.1
installations.

No storage migration or configuration change is required.

------------------------------------------------------------------------

# Ford Triplog 2.1.0

Ford Triplog 2.1 introduces a local SQLite storage backend and completes
the first major storage architecture migration of the project.

The existing JSON storage remains available during the transition.
Existing installations are not forced to change their read backend after
the update.

## 🗃️ SQLite Storage Backend

Ford Triplog now maintains a local SQLite database alongside the
existing JSON storage.

The new backend covers the main persistent Ford Triplog data, including:

-   Trips
-   Charging sessions
-   Journeys
-   Current and last Trip/Charge/Journey caches
-   GPS routes
-   User-defined charging locations
-   Pending charging locations
-   Charging metadata
-   Pause metadata
-   Charging receipts and OCR/parser state
-   User-created receipt parser profiles
-   Statistics and diagnostics

Existing IDs and stored data structures are preserved as closely as
possible so JSON and SQLite records remain comparable during the
migration period.

## 🔄 Parallel Storage and Safe Upgrade Path

Ford Triplog continues writing compatible data to JSON and SQLite during
the 2.1 transition.

Important upgrade behavior:

-   **JSON remains the default read backend after upgrading**
-   Existing users are not switched automatically to SQLite
-   SQLite can be enabled explicitly in Ford Triplog settings
-   Changing the backend reloads the integration
-   JSON remains available as a fallback while SQLite continues to be
    tested in normal use

This provides a controlled migration path without changing the storage
behavior of existing installations unexpectedly.

## ⚡ SQLite Read Mode

When SQLite is selected as the read backend, Ford Triplog reads
supported historical and configuration data directly from the local
database.

This includes:

-   Trip and charging history
-   Journey history
-   Route history
-   Charging and pause metadata
-   Receipts
-   User receipt parser profiles
-   User-defined charging locations
-   Statistics source data
-   Journey rebuild source data

SQLite-only testing no longer depends on archived Trip or Charge JSON
files for Journey rebuild or statistics calculation.

## 📊 SQL-backed Statistics

Frequently used Top Statistics can now use SQLite queries and database
views.

Database support includes:

-   Top Trip
-   Top Journey
-   Top Day
-   Top Charging
-   Top Departures & Destinations
-   Top Routes

Location-specific Home Assistant logic such as zones, charging-site
matching and GPS clustering remains in Python where appropriate.

## 🔧 Journey Rebuild

Journey maintenance has been made backend-independent.

Journey rebuild and update operations now load Trips and charging
sessions from the currently selected storage backend instead of
depending on archived JSON file paths.

This allows complete Journey rebuilding in SQLite read mode even when
archived JSON files are unavailable.

## 📈 Statistics Recalculation

Statistics are derived data and are now recalculated during integration
setup/reload from the currently selected read backend.

This prevents statistics from the previously selected backend remaining
active after switching between JSON and SQLite.

## 🧾 Receipt and Parser Storage

Receipt-related persistent metadata has been moved into dedicated SQLite
tables.

This includes:

-   Receipt metadata and OCR/parser results
-   Charging metadata
-   Pause metadata
-   User-created receipt parser profiles

Bundled parser profiles remain part of the Ford Triplog program files
and are not moved into the user database.

Existing user parser profiles are migrated into SQLite. New user parser
profiles are stored there when SQLite mode is active.

## 🛰️ Route Storage

GPS Route Tracker data is available from SQLite while preserving the
existing raw and matched route structure.

The route history and last-route reads can therefore operate without
requiring the archived JSON route files in SQLite mode.

## ⚙️ Improvements and Fixes

-   Added backend-neutral archive reads for Trips and charging sessions
-   Added incremental startup mirroring for Trips, Charges, Journeys and
    Routes
-   Unchanged JSON records are skipped instead of being written to
    SQLite again on every restart
-   SQLite-only archive records are preserved during compatibility
    mirroring
-   Added bulk mirror-index reads for Journey and Route startup
    comparison
-   Added a compact main-storage mirror snapshot to avoid repeated
    per-record SQLite lookups
-   Added a Home Assistant runtime guard for SQLite schema
    initialization
-   Added a shared initialization lock to prevent parallel duplicate
    schema setup
-   Reduced repeated metadata, charging-site and migration reads through
    runtime caching/guards
-   Cached user-defined charging locations after initial load instead of
    re-reading them for every location lookup
-   Added bulk Route lookups for multiple Trip IDs
-   Reduced redundant Top Statistics and Route History database access
-   Coalesced rapid coordinator update bursts before publishing sensor
    updates
-   Disabled redundant Home Assistant polling for push-driven Ford
    Triplog sensors
-   Fixed manual charging-cost editing when setting additional costs
    such as parking fees to `0`
-   Improved charging-cost recalculation consistency for stored home
    charging sessions
-   Fixed Journey rebuild returning zero source records in SQLite-only
    mode
-   Fixed statistics depending on the number of remaining JSON archive
    files
-   Added automatic statistics refresh after setup/reload
-   Added SQLite storage for user receipt parser profiles
-   Added SQLite storage for receipts, charging metadata and pause
    metadata
-   Added SQLite reads for user-defined charging locations
-   Added SQLite Journey and Route archive support
-   Reduced remaining hidden JSON-only read paths
-   Preserved JSON fallback behavior throughout the migration

## 🚀 Storage and Runtime Efficiency

The 2.1 storage migration also includes a number of startup and runtime
optimizations discovered during SQLite testing:

-   SQLite schema creation is performed only once per Home Assistant
    runtime
-   Journey and Route compatibility mirrors compare existing records
    before writing
-   Main Trip/Charge/cache mirroring skips unchanged records
-   Metadata migration checks run once per runtime
-   User-defined charging locations are cached after loading
-   Top Location and Top Route processing share cached location
    resolution data
-   Rapid FordPass entity-update bursts are published as a single
    coordinator update
-   Ford Triplog sensors use push updates instead of additional periodic
    Home Assistant polling

These changes substantially reduce unnecessary SQLite reads, writes and
repeated sensor recalculations during normal operation.

## ⬆️ Upgrade Notes

Ford Triplog 2.1 is designed to upgrade existing 2.0.x installations
without requiring an immediate storage-backend change.

After upgrading:

1.  Ford Triplog continues to use **JSON** as the read backend by
    default.
2.  Existing data is mirrored/migrated into the local SQLite database.
3.  Users who want to test or use the SQLite read performance can select
    **SQLite** in Ford Triplog settings.
4.  The integration reloads and recalculates statistics from the
    selected backend.
5.  JSON remains available as a fallback during the 2.1 transition.

The SQLite database is local to Home Assistant. No external database
server is required.

------------------------------------------------------------------------

# Ford Triplog 2.0.3

Ford Triplog 2.0.3 extends the Top Statistics introduced in 2.0.2,
improves location resolution and completes further translation and
storage-related cleanup.

## 📍 Top Departures & Destinations

A new **Top Departures & Destinations** sensor summarizes the most
frequently used trip start and destination locations.

Features include:

-   Top 5 departure locations
-   Top 5 destination locations
-   Trip count per location
-   Total distance associated with each location
-   GPS-based grouping to avoid duplicate entries caused by slightly
    different coordinates or address labels
-   Home Assistant zones are used as meaningful location names when
    available

## 🛣️ Top Routes

A new **Top Routes** sensor identifies the most frequently driven
directed routes.

Features include:

-   Top 5 routes by trip count
-   Direction-aware grouping, so A → B and B → A remain separate routes
-   Average distance per route
-   Average consumption where suitable trip data is available
-   Same-location routes are excluded from the ranking
-   Consumption averages only include individual trips of at least 10 km
    to avoid misleading short-trip values

## 🗺️ Improved Location Resolution

Top location statistics now use a common location resolution chain to
provide more meaningful and stable names.

Locations are resolved in the following order:

1.  Home Assistant zone
2.  User-defined Ford Triplog charging location
3.  Known OSM charging location
4.  50 m GPS cluster
5.  Stored address fallback

This allows locations such as Work, garages, shops and charging sites to
be grouped by their meaningful configured names instead of varying
street addresses.

The Home zone is stored as the stable language-neutral value `Home`.
Other Home Assistant zones use their user-defined zone names.

## ⚡ Charging Location Lookup

Known charging locations are now also available to Top Departures &
Destinations and Top Routes.

-   User-defined charging locations take priority over OSM charging
    locations
-   Custom charging-site radii are respected
-   Existing OSM charging-site lookup and configured lookup radius are
    reused
-   Charging-site location names can therefore be used even when no Home
    Assistant zone exists at that location

## 🌍 Translation and Naming Cleanup

Translation handling has been further standardized.

Improvements include:

-   English is used as the fallback language for untranslated entity
    names
-   German, English and Polish entity translations synchronized
-   New Top Departures & Destinations and Top Routes entity names
    translated
-   Language-specific labels removed from raw sensor attributes where
    possible
-   `Home` remains stable in raw attributes and can be localized by the
    dashboard
-   Entity names and stored/raw data are kept separate so changing the
    Home Assistant language does not alter underlying statistics data

## 🗃️ Recorder and Route History Cleanup

Large route attributes have been reduced to avoid Home Assistant
Recorder warnings caused by attributes exceeding the 16,384-byte storage
limit.

-   Route History no longer produces oversized Recorder attribute
    warnings
-   Route data remains available through Ford Triplog's persistent route
    storage
-   Existing stored Trip, Journey, Charge and Route data remains
    compatible

## 📊 Dashboard Examples

New Markdown dashboard examples are available for:

-   Top Departures & Destinations
-   Top Routes

The examples use the new sensor attributes directly and can localize the
stable `Home` value for display.

## ⚙️ Improvements and Fixes

-   Improved grouping of frequently visited locations
-   Added Home Assistant zone-aware location resolution
-   Added user-defined and OSM charging-site location resolution to trip
    statistics
-   Improved handling of varying geocoded addresses for the same
    physical location
-   Fixed missing regular-expression import used by location label
    scoring
-   Reduced misleading consumption statistics for very short routes
-   Removed same-location routes from Top Routes
-   Further standardized sensor names, translation keys and English
    fallbacks
-   Reduced Recorder warnings from large Route History attributes

## ⬆️ Upgrade Notes

Ford Triplog 2.0.3 is compatible with existing Ford Triplog 2.0.x stored
data.

No database or storage migration is required.

Existing Home Assistant zones and user-defined Ford Triplog charging
locations are used automatically by the new location statistics. Users
can adjust Home Assistant zone sizes where larger sites should be
treated as one location.

------------------------------------------------------------------------

# Ford Triplog 2.0.2

Ford Triplog 2.0.2 expands statistics, improves Route Tracker
reliability and road matching, and completes a number of dashboard and
translation refinements.

## 📊 Top Statistics

New native Top Statistics sensors provide quick access to notable
driving and charging records.

New statistics include:

-   **Top Trip** with distance, duration, energy use and consumption
-   **Top Journey** with Journey-level driving and energy information
-   **Top Day** aggregating all Journeys and trips of the same local
    calendar day
-   **Top Charging** with leading charging providers and locations
-   Largest charging session
-   Session count and remaining unknown-provider statistics
-   Charging costs and average price per kWh

Top Charging now refreshes automatically after stored charging data or
charging costs are changed. A Home Assistant or integration reload is no
longer required for updated cost statistics.

## 🛰️ Route Tracker Improvements

Route tracking introduced in Ford Triplog 2.0 has been refined for more
reliable everyday recording.

Improvements include:

-   Improved Route Tracker persistence and recovery
-   Better handling of trip start and end route points
-   Improved ABRP-based route recording
-   More reliable route completion and Trip ID association
-   Raw GPS route data remains preserved independently from matched
    route data

## 🗺️ OSRM Route Matching

Optional local OSRM map matching is now supported for recorded routes.

Features include:

-   Configurable local OSRM server
-   Configurable matching radius
-   Automatic road matching after trip completion
-   Raw and matched route data stored separately
-   Matching diagnostics
-   Manual rebuild of the latest route
-   DACH example configuration for Germany, Austria and Switzerland

OSRM remains completely optional. Without OSRM, Ford Triplog continues
to record and display the raw GPS route.

## 📅 Top Day

The new **Top Day** sensor aggregates driving activity by the Home
Assistant local calendar date.

It includes:

-   Total daily distance
-   Total and driving duration
-   Journey and trip counts
-   Charging information
-   Energy used and charged
-   Average consumption
-   Charging costs
-   Start and end locations
-   Associated Journey, Trip, Charge and Route IDs

This makes it possible to identify the longest recorded driving day even
when it consists of multiple Journeys.

## ⚡ Charging Statistics Improvements

Charging statistics now make better use of resolved charging locations
and providers.

Improvements include:

-   Home charging grouped as Home
-   Provider and location aggregation
-   User-defined charging locations included in statistics
-   Improved matching of charging locations
-   Unknown-provider sessions exposed separately
-   Immediate Top Charging recalculation after manual cost or stored
    charge changes

## 🌍 Translations and Entity Names

Entity naming and translations have been cleaned up and synchronized.

Improvements include:

-   German, English and Polish translation updates
-   Translatable **Charging History**
-   Translatable **Journey History**
-   Translatable **Route History**
-   Translatable shared **History Date** selector
-   Translatable **Trip Active**
-   Translation support for the new Top Statistics sensors
-   Removal of the redundant unavailable FordPass last-charge energy
    sensor

## ⚙️ Improvements and Fixes

-   Fixed Journey History aggregation when multiple separate Journeys
    exist on the same calendar date
    -   Distance, durations, energy, SoC and charging costs are now
        aggregated across all Journeys
    -   Journey timelines are merged chronologically instead of showing
        only the last Journey
    -   Average consumption and average charging price are recalculated
        from the aggregated totals
    -   Start SoC is taken from the first available Journey value and
        end SoC from the last available value
-   Improved Top Charging aggregation
-   Charging provider and location corrections are reflected in
    statistics
-   Manual charging cost changes can update Top Charging without
    reloading the integration
-   Reduced redundant sensor exposure
-   Existing Trip, Journey, Charge and Route storage remains compatible

## ⬆️ Upgrade Notes

Ford Triplog 2.0.2 is compatible with existing Ford Triplog 2.0.x stored
data.

No external database or storage migration is required.

OSRM is optional and only needs to be configured when local road
matching is desired.

------------------------------------------------------------------------

# Ford Triplog 2.0.1

Ford Triplog 2.0.1 extends the Route Tracker introduced in 2.0.0 with a
complete date-based History view for routes, Journeys, charging sessions
and charging receipts.

## 🕓 History

A shared History date selection is now available for reviewing stored
Ford Triplog data by day.

New capabilities include:

-   Shared History date selection
-   Daily Journey history
-   Daily route history
-   Daily charging history
-   Charging-only days are available in History
-   History sensors update together when the selected date changes

## 🗺️ Route History

Stored Route Tracker data can now be viewed for previously recorded
days.

Features include:

-   Native **Route History** sensor
-   Historical route loading from persistent route storage
-   Routes grouped by local Home Assistant calendar date
-   GeoJSON output for historical map visualization
-   Multiple routes from the selected day can be displayed together
-   Active and paused recovery routes are excluded from historical views
-   Existing Ford Triplog 2.0.0 route files remain compatible

## 🛣️ Journey History

The selected day can now be displayed as a complete Journey overview.

History data includes:

-   Journey summary
-   Distance and duration
-   Driving, pause and charging time
-   Energy consumption
-   Charged energy
-   Journey energy balance
-   Charging costs
-   Battery and SOC information
-   Complete Journey timeline with trips, pauses and charging sessions

## ⚡ Charging History

Charging sessions are now available for the selected History date.

History data includes:

-   Charging location
-   Charging times and duration
-   Start and end SOC
-   Charged and billed energy
-   Charging losses
-   Charging costs and price information
-   Charging source and provider information
-   Associated charging receipts

## 🧾 Receipt History

Charging receipts can now be accessed directly from the History
dashboard.

-   Receipts are linked to their charging session
-   Multiple receipts per charging session are supported
-   Receipt filename and media information are exposed to the dashboard
-   Authenticated signed receipt links are generated for dashboard
    access
-   Relative signed URLs allow the current Home Assistant host to be
    used
-   Receipt links can be opened directly from the dashboard

## 📊 Dashboard Examples

New ready-to-use History dashboard examples are included for:

-   History date selection
-   Journey history
-   Historical route map
-   Charging history
-   Charging receipts

The historical route map uses **Google Map Card** and **Config Template
Card** from HACS. The map example can be hidden automatically on days
without route data.

## ⚙️ Improvements

-   Reduced Journey diagnostic log noise
-   Improved synchronization of the History views
-   History uses the Home Assistant local timezone for date assignment
-   Existing trip, Journey, charging and route storage remains
    compatible

## ⬆️ Upgrade Notes

Ford Triplog 2.0.1 is compatible with existing Ford Triplog 2.0.0 route
data.

No external database or storage migration is required.

The new History dashboard examples are optional. Users who want to use
the historical route map need the **Google Map Card** and **Config
Template Card** custom cards installed through HACS.

------------------------------------------------------------------------

# Ford Triplog 2.0.0

Ford Triplog 2.0 introduced GPS route recording and optional local road
matching.

See the previous release notes for the complete 2.0.0 feature list.
