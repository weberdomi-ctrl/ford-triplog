# Ford Triplog 2.9.0 Beta 4

**Pre-release for testing — not a stable release.**

Version `2.9.0-beta.4`, build `29004`. Based on the `2.9.0` development branch; contains everything from [2.9.0 Beta 3](BETA3_RELEASE_NOTES.md).

## New

- **Statistics tab in the panel (#160, #161):** Driving statistics per month, year or overall, with arrows to step through periods.
  - Tiles compare a running month or year with the same days of the previous one.
  - A distance chart drills down from years to months to days.
  - A table lists the periods, followed by the longest trips and the most frequent routes and destinations.
  - A cost card shows charging at home, at work and on the road, the vehicle costs (from the first recorded trip), the total and the cost per km.
- **Vehicle overview:** The statistics tab shows the vehicle data on top: VIN, registration, first registration, odometer, warranties and insurance. For a leasing contract it also shows the end date and the allowed mileage. A projection to the end of the contract estimates the excess mileage and its cost.
- **Charging tab (#162):** Charging statistics per month, year or overall.
  - Tiles: charges, energy, costs, average price, losses, share charged at home, DC share.
  - A chart stacked by home, work and on the road.
  - The fastest and largest charges, charging locations and providers. Home and work tariffs and the Home Assistant home zone count as your own provider.
- **Insights (#163, #165):** In the statistics tab:
  - Consumption by outside temperature, with a switch for trips from 10 km.
  - Consumption by trip length.
  - A weekday/hour heatmap.
  - Consumption by elevation change between start and end (trips from 5 km).
  - Preconditioning from the grid, from the battery or not at all below 10 °C.
- **Temperature and elevation for older trips (#164):** The new service `ford_triplog.backfill_trip_climate` fills in the outside temperature (Open-Meteo historical weather archive) and the start and end elevation for trips recorded before Beta 3.
  - Existing values are never overwritten.
  - Trips of the last 6 days are skipped until the archive has them.
  - The result is shown as a notification. See [privacy](../../privacy.md#filling-in-older-trips).
- **Repair trips and charges (#166, #167):** Administrators can correct stored history in the panel instead of editing the database.
  - **Trip** (Details → *Repair trip*):
    - Change times, odometer and battery level.
    - Set the start or end on a map or to a Home Assistant zone, or take it over from the previous or next trip.
    - Delete the trip.
    - Rebuild the route from the phone positions in the Home Assistant history (kept 10 days by default) and match it to the roads again.
  - **Charge** (*Repair charge*):
    - Change times, battery level, charged and billed energy and costs.
    - Move the location; it gets a new address and a new charging-site match.
    - Merge a separately recorded session (for example a blocking fee) into a charge.
    - Delete the charge.
  - Distance, energy, consumption, losses and costs are recalculated; statistics and the journeys of the affected days are rebuilt.
  - Every repair is listed in the **Change log** below the timeline and can be undone, as long as the trip or charge was not changed again afterwards.
  - Saving a trip also repairs addresses that were stored as text instead of an address object.

## Fixed

- **Charge interruptions:** The panel counts interruptions from the recorded pauses.

## Internal

- Statistics are calculated in SQLite views (`v_trips`, `v_charges`, `v_trip_months`, `v_trip_years`) with indexes on the start time, instead of loading the whole archive in Python. A parity test compares them with the existing statistics.
- New tables: `statistics_settings` (battery capacity for older trips) and `repair_log` (state before and after each repair).
- New websocket commands for the panel: `ford_triplog/statistics`, `ford_triplog/charging_statistics`, `ford_triplog/repair` and `ford_triplog/repair_log` (administrators only for repairs).

## Known limitations

- Rebuilding a route needs the phone positions in the Home Assistant recorder; they are kept 10 days by default. Phones that only report a coarse network location give a coarse route at best.
- The vehicle overview and the cost card use the data entered under vehicle details, financing and expenses; without them those parts stay empty.
- The preconditioning comparison needs a few weeks of winter trips to be meaningful.
- Some option screens still contain German labels.

## Testing

1. Back up the Home Assistant configuration and `/config/.storage/ford_triplog/ford_triplog.db`.
2. Install `2.9.0-beta.4` (pre-release), restart Home Assistant and reload the open Triplog page once.
3. The log should contain `Ford Triplog 2.9.0-beta.4 (build 29004) initialized`.
4. Open the **Statistics** and **Charging** tabs and step through months and years.
5. Optional: run `ford_triplog.backfill_trip_climate` (Developer tools → Actions) for older trips, then check the insights.
6. Optional: open *Repair trip* or *Repair charge* on a wrong entry, save, and check the **Change log**; *Undo* restores the previous state.

Please report problems in the GitHub issues with the relevant log lines (Settings → System → Logs, filter `ford_triplog`).

Full test suite: 229 tests (`test/`) and 70 tests in a real Home Assistant (`tests_ha/`) passed.
