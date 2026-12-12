# Installation

Ford Triplog is distributed through the Home Assistant Marketplace. Since Home Assistant 2026.11 the Marketplace is built into Home Assistant and replaces the separate Home Assistant Community Store (HACS). On older Home Assistant versions, install Ford Triplog through HACS.

Installation only takes a few minutes and does not require any manual file copying.

---

# Requirements

Before installing Ford Triplog, ensure the following requirements are met.

## Home Assistant

- Home Assistant 2026.6 or newer

Earlier versions may work but are not officially supported.

---

## Marketplace or HACS

- **Home Assistant 2026.11 or newer:** use **Settings → Marketplace**. Nothing needs to be installed first.
- **Home Assistant 2026.6 to 2026.10:** use HACS. If HACS is not installed yet, follow the official installation guide: https://hacs.xyz/

---

## Vehicle Data Integration

Ford Triplog requires compatible Home Assistant vehicle entities.

Ford Connect is the recommended source for Ford vehicles; FordPass and other compatible vehicle-data integrations can also be used. The selected vehicle entities can be changed later without deleting the existing Triplog history.

Make sure your vehicle data source is correctly connected and the following entities are available:

- Vehicle Tracker
- Odometer
- State of Charge (SOC)
- Ignition

---

# Installation

## Step 1

Open **Settings → Marketplace** (Home Assistant 2026.11 or newer) or **HACS** (older versions).

---

## Step 2

Search for:

```
Ford Triplog
```

Open the integration page.

---

## Step 3

Click

```
Download
```

Wait until the download has finished.

---

## Step 4

Restart Home Assistant.

This step is required after the first installation.

---

## Step 5

Open

```
Settings
→ Devices & Services
→ Add Integration
```

Search for

```
Ford Triplog
```

Select the integration.

---

# Initial Configuration

During setup you will be asked to select four vehicle entities. These selections can be changed later in the Ford Triplog options.

## Vehicle Tracker

The tracker entity representing your vehicle.

Example:

```
device_tracker.ford_explorer
```

---

## Ignition Sensor

Entity indicating whether the vehicle ignition is on.

Example:

```
binary_sensor.explorer_ignition
```

---

## Odometer

Current vehicle mileage.

Example:

```
sensor.explorer_odometer
```

---

## State of Charge

Battery charge level.

Example:

```
sensor.explorer_soc
```

---

# Optional Settings

After installation, additional options are available.

## Smart Trip

Combines short stops into one continuous journey.

Useful for:

- Shopping
- Charging stops
- Picking up passengers
- Short breaks

---

## Smart Trip Timeout

Defines how long a stop may last before a trip is considered finished.

Typical values:

| Timeout | Result |
|----------|--------|
| 60 seconds | Very aggressive merging |
| 180 seconds | Recommended |
| 300 seconds | Conservative |

---

## Battery Capacity

Allows entering the usable battery capacity.

This improves energy calculations.

Example:

```
79 kWh
```

---

## Charging Database Country

Select the OpenStreetMap charging database to use.

Supported countries depend on the available downloadable databases.

The selected country can be changed later at any time.

---

# Download Charging Database

Open

```
Settings
→ Devices & Services
→ Ford Triplog
→ Configure
```

Select

```
Download Charging Database
```

Choose the desired country.

The database is downloaded automatically and stored locally.

---

# Changing Vehicle Data Source

The configured tracker, ignition, odometer and SOC entities can be changed later.

This can be used to migrate between compatible vehicle-data integrations while preserving the existing Ford Triplog history.

---

# Installing or Upgrading to Stable 2.8.0

Version `2.8.0` (build `28011`) is available once the corresponding GitHub tag and release are published.

1. Back up the Home Assistant configuration, `/config/.storage/ford_triplog/ford_triplog.db`, and any stored receipts/documents.
2. Open **Ford Triplog** in the Marketplace (or in HACS on older Home Assistant versions) and install the update. You do not need to enable pre-release versions.
3. Restart Home Assistant. Check that the integration reports `2.8.0` (build `28011`) and confirm the entities and historical trips/charges.
4. Open the **Triplog** panel and reload the page once without cache (Ctrl+F5, or Cmd+Shift+R on a Mac) so the browser loads the new panel script.
5. Select your vehicle once in the shared vehicle selector. From then on the selection is kept across restarts.
6. Verify existing tariff settings, charging-energy meter entities and Route Tracker settings after upgrading.

For a manual installation, use files from the same published `2.8.0` tag; do not mix stable and beta source files.


## Fresh single-vehicle installations

An internal `vehicle_id` of **2 or higher** is valid even when only one vehicle is configured. Since 2.7.0, Ford Triplog creates the shared entity set for the owner ConfigEntry regardless of that number. There is **no need to modify the SQLite database**, recreate the integration or delete history.

The shared dashboard entities are created once; selecting another vehicle changes the displayed vehicle data without duplicating the entity IDs. See [Configuration](configuration.md) and [Troubleshooting](troubleshooting.md).

---

# Updating

Updates are installed through the Marketplace (or HACS on older Home Assistant versions).

Steps:

1. Open **Settings → Marketplace** or HACS
2. Update Ford Triplog
3. Restart Home Assistant

Existing trips, charging sessions and statistics are preserved automatically.

---

# Migration

Ford Triplog automatically migrates stored data when upgrading to newer versions.

No manual migration is required.

If a migration cannot be completed safely, the integration preserves the existing data and reports the problem in the Home Assistant log.

---

# Verifying the Installation

After setup you should see:

- Ford Triplog device
- Trip sensors
- Charging sensors
- Statistics sensors

The integration will automatically start recording new trips and charging sessions.

No further configuration is required.

---

# Troubleshooting

## Integration not found

Verify:

- The Marketplace (Home Assistant 2026.11 or newer) or HACS is available.
- Home Assistant has been restarted after installation.

---

## No trips are recorded

Verify that:

- the tracker updates correctly
- the ignition entity changes state
- the odometer increases while driving
- the SOC sensor reports valid values

---

## Charging sessions are not detected

Verify:

- SOC updates while charging
- the charging database has been downloaded (optional)
- charging locations are configured correctly if using custom locations

---

## Need More Help?

See:

- [Configuration](configuration.md)
- [Troubleshooting](troubleshooting.md)
- [FAQ](faq.md)